import json
import hashlib
import logging
import secrets
from xml.etree import ElementTree
from smtplib import SMTPException
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps
from urllib.parse import urlsplit

import razorpay
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import (
    SESSION_KEY,
    authenticate,
    get_user_model,
    login,
    logout,
    update_session_auth_hash,
)
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.core.paginator import Paginator
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import DatabaseError, IntegrityError, OperationalError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import Exists, F, Q, Sum
from django.contrib.sessions.models import Session
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_noop as N_
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.views.i18n import set_language as django_set_language

from .forms import (
    AdminInvitationForm,
    AdminReviewForm,
    AdminReassignmentForm,
    AreaAdminApplicationForm,
    AreaAdminApplicationReviewForm,
    AreaScopeForm,
    AdminListingRevisionForm,
    BulkRequirementForm,
    ComplaintActionForm,
    ComplaintForm,
    DealerStockForm,
    DriverTripRequestForm,
    EquipmentListingForm,
    EquipmentOrderActionForm,
    EquipmentOrderForm,
    ForgotPasswordForm,
    FarmerOfferForm,
    JobForm,
    LabBookingForm,
    LabReportForm,
    LabTestForm,
    PasswordSetForm,
    ListingForm,
    ListingRevisionForm,
    LoginForm,
    PayoutDetailsForm,
    ProfileForm,
    RegistrationForm,
    ReviewForm,
    ROLE_DOCUMENT_KINDS,
    TranslatablePasswordChangeForm,
    TractorEnquiryActionForm,
    TractorEnquiryForm,
    TractorListingForm,
    VehicleForm,
    VerificationDocumentForm,
)
from .models import (
    AdminAuditLog,
    AdminInvitation,
    AreaAdminApplication,
    AreaAdminAssignment,
    BulkOrder,
    BulkRequirement,
    Complaint,
    DeliveryTask,
    DriverProfile,
    DriverTrip,
    EquipmentListing,
    EquipmentOrder,
    FarmerOffer,
    Job,
    JobApplication,
    LabBooking,
    LabPayment,
    LabProfile,
    LabReport,
    LabTest,
    Listing,
    LoginAttempt,
    Order,
    OrderRefund,
    OTPChallenge,
    Payment,
    Review,
    ServiceArea,
    SellerLedger,
    StockMovement,
    User,
    TractorEnquiry,
    TractorListing,
    Vehicle,
    VehicleBooking,
    VerificationDocument,
)
from .services import (
    ServiceError,
    approve_vehicle_booking,
    create_order,
    create_razorpay_order,
    create_upload_signature,
    create_listing_media_signature,
    delete_unreferenced_listing_media,
    create_document_upload_signature,
    issue_otp,
    notify,
    initiate_order_refund,
    save_encrypted_payout_details,
    otp_failure_status,
    process_razorpay_webhook,
    rollback_unpaid_order,
    verify_otp,
    verify_razorpay_payment,
    verify_webhook_signature,
    validate_verification_asset,
    create_registration_upload_signature,
    create_lab_report_upload_signature,
    create_lab_razorpay_order,
    validate_private_upload,
    create_profile_photo_signature,
    create_registration_profile_photo_signature,
    validate_profile_photo_url,
    verify_listing_media_assets,
    verify_lab_razorpay_payment,
    transition_driver_trip,
)
from .document_gates import (
    document_gate_for,
    eligible_dealer_ids,
    filter_document_eligible,
    has_required_documents,
)
from .seo import INDEXABLE_URL_NAMES
from .permissions import (
    EARNING_ROLES,
    MARKETPLACE_BUYER_ROLES,
    area_admin_can,
    area_admin_scopes,
    area_scope_query,
    has_role_access,
    is_super_admin,
    object_matches_area,
    record_admin_action,
    require_super_admin,
    user_serves_district,
)

logger = logging.getLogger(__name__)
UserModel = get_user_model()
ROLE_ROUTES = {
    User.Role.FARMER: "farmer",
    User.Role.SHOPKEEPER: "shopkeeper",
    User.Role.PHARMA: "pharma",
    User.Role.COMPANY: "company",
    User.Role.WORKER: "worker",
    User.Role.DELIVERY: "delivery",
    User.Role.VEHICLE: "vehicle",
    User.Role.DRIVER: "driver",
    User.Role.LAB_OWNER: "lab",
    User.Role.TRACTOR_DEALER: "tractor-dealer",
    User.Role.EQUIPMENT_DEALER: "equipment-dealer",
    User.Role.AREA_ADMIN: "area-admin",
    User.Role.ADMIN: "admin",
}
SELLER_ROLES = {
    User.Role.FARMER,
    User.Role.SHOPKEEPER,
    User.Role.PHARMA,
    User.Role.COMPANY,
}
DEALER_ROLES = {User.Role.TRACTOR_DEALER, User.Role.EQUIPMENT_DEALER}
MEDIA_UPLOAD_ROLES = SELLER_ROLES | DEALER_ROLES
MEDIA_UPLOAD_ROLES.add(User.Role.VEHICLE)


def client_ip(request):
    return request.META.get("REMOTE_ADDR")


def invalidate_user_sessions(user):
    user_id = str(user.pk)
    for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
        session_data = session.get_decoded()
        associated_ids = (
            session_data.get(SESSION_KEY),
            session_data.get("account_review_user_id"),
            session_data.get("account_review_otp_user_id"),
            session_data.get("pending_resubmission_user_id"),
        )
        if user_id in {str(value) for value in associated_ids if value is not None}:
            session.delete()


def require_listing_documents(request):
    if has_required_documents(request.user):
        return None
    messages.error(
        request,
        _(
            "Required documents must be approved and current before you can create "
            "or edit listings. Review their status on the Documents page."
        ),
    )
    return redirect("account_documents")


def signed_in_destination(user):
    if user.account_status != User.AccountStatus.APPROVED:
        return redirect("login")
    if is_super_admin(user):
        return redirect("super_admin_dashboard")
    if user.role == User.Role.AREA_ADMIN:
        return redirect("area_admin_dashboard")
    return redirect("dashboard")


def apply_preferred_language(response, user):
    language = user.preferred_language
    if language in dict(settings.LANGUAGES):
        response.set_cookie(
            settings.LANGUAGE_COOKIE_NAME,
            language,
            max_age=settings.LANGUAGE_COOKIE_AGE,
            path=settings.LANGUAGE_COOKIE_PATH,
            domain=settings.LANGUAGE_COOKIE_DOMAIN,
            secure=settings.LANGUAGE_COOKIE_SECURE,
            httponly=settings.LANGUAGE_COOKIE_HTTPONLY,
            samesite=settings.LANGUAGE_COOKIE_SAMESITE,
        )
    return response


def set_language_preference(request):
    response = django_set_language(request)
    language = request.POST.get("language", "")
    if request.user.is_authenticated and language in dict(settings.LANGUAGES):
        UserModel.objects.filter(pk=request.user.pk).update(preferred_language=language)
    return response


def _area_admin_assignments_for_user(user, capability="users"):
    assignments = AreaAdminAssignment.objects.filter(
        administrator__role=User.Role.AREA_ADMIN,
        administrator__account_status=User.AccountStatus.APPROVED,
        administrator__is_active=True,
    ).select_related("administrator", "area")
    matched = []
    district = (user.district or "").strip().casefold()
    pincode = (user.pincode or "").strip()
    for assignment in assignments:
        if capability not in assignment.permissions:
            continue
        area = assignment.area
        if (
            area.district and area.district.casefold() == district
        ) or (area.pincode and area.pincode == pincode):
            matched.append(assignment)
    return matched


def _area_admin_coverage_query(capability="users"):
    assignments = AreaAdminAssignment.objects.filter(
        administrator__role=User.Role.AREA_ADMIN,
        administrator__account_status=User.AccountStatus.APPROVED,
        administrator__is_active=True,
    ).select_related("administrator", "area")
    eligible = [
        assignment for assignment in assignments
        if capability in assignment.permissions
    ]
    return area_scope_query(eligible, "district", "pincode")


def role_required(*roles):
    def decorate(view):
        @wraps(view)
        @login_required
        def guarded(request, *args, **kwargs):
            if (
                request.user.account_status != User.AccountStatus.APPROVED
                or not any(has_role_access(request.user, role) for role in roles)
            ):
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return guarded

    return decorate


def home(request):
    listings = filter_document_eligible(
        Listing.objects.filter(
            active=True,
            status=Listing.Status.APPROVED,
            seller__account_status=User.AccountStatus.APPROVED,
        )
        .select_related("seller"),
        "seller",
    )
    if request.user.is_authenticated:
        listings = listings.exclude(seller=request.user)
    listings = listings[:6]
    return render(request, "market/home.html", {"listings": listings})


def information_page(request, page):
    pages = {
        "about": (_("About InnovateFarmEasy360"), _("A trusted digital marketplace connecting India's farming communities.")),
        "privacy": (_("Privacy policy"), _("We use account and transaction data only to operate and protect InnovateFarmEasy360.")),
        "terms": (_("Terms of service"), _("Use accurate listings, honour accepted orders, and follow applicable Indian laws.")),
        "refunds": (_("Refund policy"), _("Refunds are reviewed against payment status and the order's recorded outcome.")),
    }
    title, body = pages[page]
    return render(request, "market/information.html", {"title": title, "body": body})


def notify_account_approval_request(user):
    assignments = _area_admin_assignments_for_user(user)
    area_admins = UserModel.objects.filter(
        pk__in=[assignment.administrator_id for assignment in assignments]
    )
    if area_admins.exists():
        recipients = area_admins
        url = "/area-admin/"
    else:
        recipients = UserModel.objects.filter(
            role=User.Role.ADMIN,
            is_superuser=True,
            account_status=User.AccountStatus.APPROVED,
            is_active=True,
        )
        url = "/super-admin/"
    for recipient in recipients:
        notify(recipient, lambda: _("A verified user account is waiting for approval."), url)
    notify(user, lambda: _("Your verified account is waiting for approval."), "/login/")


def notify_super_admins(message, url="/super-admin/"):
    administrators = UserModel.objects.filter(
        role=User.Role.ADMIN,
        is_superuser=True,
        account_status=User.AccountStatus.APPROVED,
        is_active=True,
    )
    for administrator in administrators:
        notify(administrator, message, url)


def notify_professional_review(user):
    if user.role in {User.Role.DRIVER, User.Role.LAB_OWNER}:
        notify_super_admins(
            lambda: _("A professional profile is waiting for Super Admin review.")
        )


def area_admin_apply(request):
    if request.user.is_authenticated:
        return signed_in_destination(request.user)
    form = AreaAdminApplicationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"].strip().lower()
        existing = UserModel.objects.filter(email__iexact=email).first()
        if existing and (
            existing.role != User.Role.AREA_ADMIN
            or existing.account_status != User.AccountStatus.REJECTED
        ):
            form.add_error("email", _("An account already uses this email or an application is pending."))
        else:
            with transaction.atomic():
                if existing:
                    applicant = existing
                    applicant.first_name = form.cleaned_data["first_name"]
                    applicant.last_name = form.cleaned_data["last_name"]
                    applicant.phone = form.cleaned_data["phone"]
                    applicant.preferred_language = form.cleaned_data["preferred_language"]
                    applicant.account_status = User.AccountStatus.PENDING
                    applicant.status_reason = ""
                    applicant.email_verified = False
                    applicant.is_active = False
                    applicant.set_password(form.cleaned_data["password"])
                    applicant.save(
                        update_fields=[
                            "first_name",
                            "last_name",
                            "phone",
                            "preferred_language",
                            "account_status",
                            "status_reason",
                            "email_verified",
                            "is_active",
                            "password",
                        ]
                    )
                else:
                    applicant = UserModel(
                        email=email,
                        role=User.Role.AREA_ADMIN,
                        first_name=form.cleaned_data["first_name"],
                        last_name=form.cleaned_data["last_name"],
                        phone=form.cleaned_data["phone"],
                        preferred_language=form.cleaned_data["preferred_language"],
                        account_status=User.AccountStatus.PENDING,
                        email_verified=False,
                        is_active=False,
                        is_staff=False,
                        is_superuser=False,
                    )
                    applicant.set_password(form.cleaned_data["password"])
                    applicant.save()
                application = AreaAdminApplication.objects.create(
                    user=applicant,
                    requested_areas=form.cleaned_data["requested_areas"],
                )
            request.session["pending_area_admin_application_id"] = application.pk
            request.session.pop("pending_verify_email", None)
            try:
                issue_otp(email, OTPChallenge.Purpose.VERIFY, client_ip(request))
            except ServiceError as error:
                messages.error(request, str(error))
                return redirect("verify_otp")
            messages.success(request, _("Check your email to verify your Area Administrator application."))
            return redirect("verify_otp")
    return render(request, "market/area_admin_apply.html", {"form": form})


@require_http_methods(["GET", "POST"])
def contact(request):
    if request.method == "POST":
        name = request.POST.get("name", "").strip()[:120]
        email = request.POST.get("email", "").strip()[:254]
        message = request.POST.get("message", "").strip()
        if not name or not email or not message or len(message) > 4000:
            messages.error(request, _("Please provide your name, email and a message under 4,000 characters."))
        elif not settings.EMAIL_HOST_USER:
            messages.error(request, _("Contact email is not configured yet. Please try again later."))
        else:
            from django.core.mail import send_mail

            try:
                send_mail(
                    f"InnovateFarmEasy360 contact from {name}",
                    f"Reply to: {email}\n\n{message}",
                    settings.DEFAULT_FROM_EMAIL,
                    [settings.EMAIL_HOST_USER],
                    fail_silently=False,
                )
            except (OSError, SMTPException):
                logger.exception("Contact form email delivery failed")
                messages.error(request, _("We could not deliver your message. Please try again later."))
            else:
                messages.success(request, _("Your message has been sent."))
                return redirect("contact")
    return render(request, "market/contact.html")


def register(request, role):
    if request.user.is_authenticated:
        return signed_in_destination(request.user)
    valid_roles = {
        User.Role.FARMER, User.Role.SHOPKEEPER, User.Role.PHARMA, User.Role.COMPANY,
        User.Role.WORKER, User.Role.DELIVERY, User.Role.VEHICLE, User.Role.DRIVER,
        User.Role.LAB_OWNER,
        User.Role.TRACTOR_DEALER,
        User.Role.EQUIPMENT_DEALER,
    }
    if role not in valid_roles:
        raise PermissionDenied
    upload_nonce = request.session.get("registration_upload_nonce")
    if not upload_nonce:
        upload_nonce = secrets.token_urlsafe(32)
        request.session["registration_upload_nonce"] = upload_nonce
    form_data = request.POST if request.method == "POST" else None
    form = RegistrationForm(form_data, role=role)
    if request.method == "POST" and form.is_valid():
        uploaded_asset = None
        profile_photo_url = form.cleaned_data["profile_photo_url"]
        if profile_photo_url:
            try:
                validate_profile_photo_url(
                    profile_photo_url,
                    f"innovatefarmeasy360/registrations/{upload_nonce}/profile",
                )
            except (ServiceError, ValidationError) as error:
                form.add_error("profile_photo_url", str(error))
        if role in {User.Role.DRIVER, User.Role.LAB_OWNER}:
            public_id = (
                form.cleaned_data["licence_photo_id"]
                if role == User.Role.DRIVER
                else form.cleaned_data["lab_document_id"]
            )
            file_format = (
                form.cleaned_data["licence_photo_format"]
                if role == User.Role.DRIVER
                else form.cleaned_data["lab_document_format"]
            )
            try:
                uploaded_asset = validate_private_upload(
                    public_id,
                    f"innovatefarmeasy360/registrations/{upload_nonce}",
                    file_format,
                    {"pdf", "jpg", "jpeg", "png", "webp"},
                )
            except (ServiceError, ValidationError) as error:
                form.add_error(None, str(error))
        if form.is_valid():
            try:
                with transaction.atomic():
                    user = form.save(role)
                    if role == User.Role.DRIVER:
                        DriverProfile.objects.create(
                            user=user,
                            licence_number=form.cleaned_data["licence_number"],
                            licence_type=form.cleaned_data["licence_type"],
                            licence_expiry=form.cleaned_data["licence_expiry"],
                            licence_document_id=uploaded_asset["public_id"],
                            licence_document_format=uploaded_asset["format"].lower(),
                            experience_years=form.cleaned_data["experience_years"],
                            service_districts=form.cleaned_data["service_districts"],
                        )
                    elif role == User.Role.LAB_OWNER:
                        LabProfile.objects.create(
                            user=user,
                            lab_name=form.cleaned_data["lab_name"],
                            registration_number=form.cleaned_data["registration_number"],
                            address=form.cleaned_data["lab_address"],
                            service_areas=form.cleaned_data["service_areas"],
                            registration_document_id=uploaded_asset["public_id"],
                            registration_document_format=uploaded_asset["format"].lower(),
                        )
                    elif role == User.Role.VEHICLE:
                        Vehicle.objects.create(
                            owner=user,
                            vehicle_type=form.cleaned_data["vehicle_type"],
                            registration_number=form.cleaned_data["vehicle_number"],
                            capacity_kg=form.cleaned_data["vehicle_capacity_kg"],
                            rate_per_km=form.cleaned_data["vehicle_rate_per_km"],
                            district=user.district,
                            listing_type=form.cleaned_data["vehicle_listing_type"],
                            sale_price=form.cleaned_data.get("vehicle_sale_price"),
                            insurance_expiry=form.cleaned_data["vehicle_insurance_expiry"],
                            puc_expiry=form.cleaned_data["vehicle_puc_expiry"],
                            status=Vehicle.Status.PENDING,
                            active=False,
                        )
                issue_otp(user.email, OTPChallenge.Purpose.VERIFY, client_ip(request))
            except IntegrityError:
                messages.error(request, _("An account already uses this email."))
            except ServiceError as error:
                if "user" in locals():
                    request.session["pending_verify_email"] = user.email
                    messages.error(
                        request,
                        f"{error} You can request another code from the verification page.",
                    )
                    return redirect("verify_otp")
                messages.error(request, _("We could not start email verification. Please try again."))
            else:
                request.session.pop("registration_upload_nonce", None)
                request.session["pending_verify_email"] = user.email
                messages.success(request, _("Check your email for the six-digit activation code."))
                return redirect("verify_otp")
    return render(
        request,
        "market/register.html",
        {
            "form": form,
            "role": role,
            "role_label": dict(User.Role.choices)[role],
            "upload_nonce": upload_nonce,
            "registration_signature_url": reverse("registration_upload_signature"),
        },
    )


@require_POST
def registration_upload_signature(request):
    role = request.POST.get("role")
    if role not in {User.Role.DRIVER, User.Role.LAB_OWNER, "profile_photo"}:
        raise PermissionDenied
    nonce = request.session.get("registration_upload_nonce")
    if not nonce:
        raise PermissionDenied
    try:
        if role == "profile_photo":
            signature = create_registration_profile_photo_signature(nonce)
        else:
            signature = create_registration_upload_signature(nonce)
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)
    return JsonResponse(signature)


@require_http_methods(["GET", "POST"])
def verify_otp_view(request):
    if request.user.is_authenticated:
        return signed_in_destination(request.user)
    admin_login_email = request.session.get("pending_admin_login_email")
    application_id = request.session.get("pending_area_admin_application_id")
    resubmission_id = request.session.get("pending_resubmission_user_id")
    resubmission_user = (
        UserModel.objects.filter(
            pk=resubmission_id,
            account_status=User.AccountStatus.REJECTED,
            email_verified=True,
        ).first()
        if resubmission_id
        else None
    )
    if resubmission_id and not resubmission_user:
        request.session.pop("pending_resubmission_user_id", None)
    application = None
    if application_id:
        application = AreaAdminApplication.objects.filter(
            pk=application_id,
            status=AreaAdminApplication.Status.PENDING,
        ).select_related("user").first()
        if not application:
            request.session.pop("pending_area_admin_application_id", None)
    email = (
        admin_login_email
        or (application.user.email if application else None)
        or (resubmission_user.email if resubmission_user else None)
        or request.session.get("pending_verify_email")
    )
    purpose = (
        OTPChallenge.Purpose.ADMIN_LOGIN if admin_login_email else OTPChallenge.Purpose.VERIFY
    )
    if not email:
        return redirect("register_roles")
    if request.method == "POST":
        code = request.POST.get("code", "").strip()
        if not (len(code) == 6 and code.isdigit()):
            messages.error(request, _("Enter the six-digit code."))
        elif verify_otp(email, purpose, code):
            user = get_object_or_404(UserModel, email__iexact=email)
            if admin_login_email:
                if (
                    user.role not in {User.Role.ADMIN, User.Role.AREA_ADMIN}
                    or user.account_status != User.AccountStatus.APPROVED
                ):
                    request.session.pop("pending_admin_login_email", None)
                    raise PermissionDenied
                request.session.pop("pending_admin_login_email", None)
                request.session["admin_otp_verified"] = True
                login(request, user, backend="market.auth.EmailBackend")
                return apply_preferred_language(redirect("dashboard"), user)
            if application:
                with transaction.atomic():
                    application = AreaAdminApplication.objects.select_for_update().select_related("user").get(
                        pk=application.pk,
                        status=AreaAdminApplication.Status.PENDING,
                    )
                    application.email_verified = True
                    application.save(update_fields=["email_verified"])
                    user.email_verified = True
                    user.is_active = False
                    user.account_status = User.AccountStatus.PENDING
                    user.save(update_fields=["email_verified", "is_active", "account_status"])
                request.session.pop("pending_area_admin_application_id", None)
                request.session["area_admin_application_status_id"] = application.pk
                for administrator in UserModel.objects.filter(
                    role=User.Role.ADMIN,
                    is_superuser=True,
                    is_active=True,
                    account_status=User.AccountStatus.APPROVED,
                ):
                    notify(
                        administrator,
                        lambda: _("A verified Area Administrator application is waiting for review."),
                        "/super-admin/",
                    )
                notify(
                    user,
                    lambda: _("Your Area Administrator application was verified and is awaiting review."),
                    "/login/",
                )
                messages.success(request, _("Your application was verified and sent to the Super Admin."))
                return redirect("area_admin_application_status")
            if resubmission_user:
                request.session.pop("pending_resubmission_user_id", None)
                request.session["account_review_user_id"] = resubmission_user.pk
                request.session["account_review_otp_user_id"] = resubmission_user.pk
                return redirect("account_status")
            user.email_verified = True
            user.is_active = False
            user.account_status = User.AccountStatus.PENDING
            user.save(update_fields=["email_verified", "is_active", "account_status"])
            del request.session["pending_verify_email"]
            request.session["account_review_user_id"] = user.pk
            notify_account_approval_request(user)
            messages.success(request, _("Your email is verified. Your account is waiting for approval."))
            return redirect("account_status")
        else:
            status = otp_failure_status(email, purpose)
            if status == "expired":
                messages.error(request, _("That code has expired or was already used. Request a new code."))
            elif status == "locked":
                messages.error(request, _("Too many incorrect codes. Request a new code to continue."))
            else:
                messages.error(request, _("That code is incorrect. Check it and try again."))
    return render(
        request,
        "market/verify_otp.html",
        {
            "email": email,
            "is_admin_login": bool(admin_login_email),
            "is_resubmission": bool(resubmission_user),
        },
    )


@require_POST
def resend_otp(request):
    admin_login_email = request.session.get("pending_admin_login_email")
    application_id = request.session.get("pending_area_admin_application_id")
    resubmission_id = request.session.get("pending_resubmission_user_id")
    resubmission_user = (
        UserModel.objects.filter(
            pk=resubmission_id,
            account_status=User.AccountStatus.REJECTED,
            email_verified=True,
        ).first()
        if resubmission_id
        else None
    )
    application = (
        AreaAdminApplication.objects.filter(
            pk=application_id,
            status=AreaAdminApplication.Status.PENDING,
        ).select_related("user").first()
        if application_id
        else None
    )
    email = (
        admin_login_email
        or (application.user.email if application else None)
        or (resubmission_user.email if resubmission_user else None)
        or request.session.get("pending_verify_email")
    )
    if not email:
        return redirect("register_roles")
    try:
        purpose = (
            OTPChallenge.Purpose.ADMIN_LOGIN if admin_login_email else OTPChallenge.Purpose.VERIFY
        )
        issue_otp(email, purpose, client_ip(request))
    except ServiceError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, _("A new code has been emailed."))
    return redirect("verify_otp")


@require_http_methods(["GET", "POST"])
def login_view(request):
    if request.user.is_authenticated:
        return signed_in_destination(request.user)
    form_data = request.POST if request.method == "POST" else None
    form = LoginForm(form_data)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"].strip().lower()
        window = timezone.now() - timedelta(hours=1)
        failed = LoginAttempt.objects.filter(successful=False, created_at__gte=window)
        blocked = failed.filter(email__iexact=email).count() >= 8 or failed.filter(
            ip_address=client_ip(request)
        ).count() >= 20
        if blocked:
            messages.error(request, _("Invalid email or password"))
        else:
            user = authenticate(request, email=email, password=form.cleaned_data["password"])
            applicant = UserModel.objects.filter(email__iexact=email).first()
            password_valid = bool(
                user
                or (
                    applicant
                    and applicant.check_password(form.cleaned_data["password"])
                )
            )
            LoginAttempt.objects.create(
                email=email,
                ip_address=client_ip(request),
                successful=password_valid,
            )
            if user:
                if user.role in {User.Role.ADMIN, User.Role.AREA_ADMIN}:
                    try:
                        issue_otp(email, OTPChallenge.Purpose.ADMIN_LOGIN, client_ip(request))
                    except ServiceError as error:
                        messages.error(request, str(error))
                        return render(request, "market/login.html", {"form": form})
                    else:
                        request.session["pending_admin_login_email"] = user.email
                        return redirect("verify_otp")
                login(request, user)
                return apply_preferred_language(signed_in_destination(user), user)
            if password_valid and applicant:
                if not applicant.email_verified:
                    request.session["pending_verify_email"] = applicant.email
                    return redirect("verify_otp")
                if applicant.role == User.Role.AREA_ADMIN:
                    application = applicant.area_admin_applications.order_by("-created_at").first()
                    request.session["area_admin_application_status_id"] = application.pk if application else None
                    return redirect("area_admin_application_status")
                if applicant.account_status == User.AccountStatus.PENDING:
                    request.session["account_review_user_id"] = applicant.pk
                    messages.info(
                        request,
                        _("Your account approval is pending with your Area Admin."),
                    )
                    return redirect("account_status")
                if applicant.account_status == User.AccountStatus.REJECTED:
                    try:
                        issue_otp(
                            applicant.email,
                            OTPChallenge.Purpose.VERIFY,
                            client_ip(request),
                        )
                    except ServiceError as error:
                        messages.error(request, str(error))
                        return render(
                            request,
                            "market/login.html",
                            {"form": form, "support_email": settings.SUPPORT_EMAIL},
                        )
                    request.session["pending_resubmission_user_id"] = applicant.pk
                    return redirect("verify_otp")
                if applicant.account_status == User.AccountStatus.SUSPENDED:
                    messages.error(
                        request,
                        _("Your account has been suspended. For help, contact support."),
                    )
                    return render(
                        request,
                        "market/login.html",
                        {
                            "form": form,
                            "support_email": settings.SUPPORT_EMAIL,
                            "show_support_email": True,
                        },
                    )
            messages.error(request, _("Invalid email or password"))
    return render(
        request,
        "market/login.html",
        {"form": form, "support_email": settings.SUPPORT_EMAIL},
    )


def account_status(request):
    applicant_id = request.session.get("account_review_user_id")
    applicant = get_object_or_404(
        UserModel.objects.exclude(account_status=User.AccountStatus.APPROVED),
        pk=applicant_id,
    )
    if (
        applicant.account_status == User.AccountStatus.REJECTED
        and request.session.get("account_review_otp_user_id") != applicant.pk
    ):
        request.session.pop("account_review_user_id", None)
        return redirect("login")
    if applicant.account_status == User.AccountStatus.SUSPENDED and request.method == "POST":
        raise PermissionDenied
    form = ProfileForm(
        request.POST if request.method == "POST" else None,
        instance=applicant,
    )
    if request.method == "POST" and form.is_valid():
        photo_url = form.cleaned_data["profile_photo_url"]
        if photo_url and photo_url != applicant.profile_photo_url:
            try:
                validate_profile_photo_url(
                    photo_url,
                    f"innovatefarm/{applicant.pk}/profile-photo",
                )
            except (ServiceError, ValidationError) as error:
                form.add_error("profile_photo_url", str(error))
        if form.is_valid():
            with transaction.atomic():
                applicant = UserModel.objects.select_for_update().get(pk=applicant.pk)
                if applicant.account_status not in {
                    User.AccountStatus.PENDING,
                    User.AccountStatus.REJECTED,
                }:
                    raise PermissionDenied
                form.instance = applicant
                form.save()
                if applicant.account_status == User.AccountStatus.REJECTED and "resubmit" in request.POST:
                    applicant.account_status = User.AccountStatus.PENDING
                    applicant.status_reason = ""
                    applicant.is_active = False
                    applicant.save(update_fields=["account_status", "status_reason", "is_active"])
            if applicant.account_status == User.AccountStatus.PENDING and "resubmit" in request.POST:
                notify_account_approval_request(applicant)
                messages.success(request, _("Your updated details were resubmitted for approval."))
            else:
                messages.success(request, _("Your profile has been updated."))
            return redirect("account_status")
    documents = applicant.verification_documents.select_related("reviewer").all()
    return render(
        request,
        "market/account_status.html",
        {
            "applicant": applicant,
            "form": form,
            "documents": documents,
            "document_form": VerificationDocumentForm(user=applicant),
            "support_email": settings.SUPPORT_EMAIL,
            "profile_signature_url": reverse("profile_photo_upload_signature"),
        },
    )


def area_admin_application_status(request):
    application_id = request.session.get("area_admin_application_status_id")
    application = get_object_or_404(
        AreaAdminApplication.objects.select_related("user"),
        pk=application_id,
    )
    return render(
        request,
        "market/area_admin_application_status.html",
        {"application": application},
    )


@require_POST
@login_required
def logout_view(request):
    logout(request)
    return redirect("home")


@require_http_methods(["GET", "POST"])
def forgot_password(request):
    form_data = request.POST if request.method == "POST" else None
    form = ForgotPasswordForm(form_data)
    if request.method == "POST" and form.is_valid():
        email = form.cleaned_data["email"]
        request.session["reset_email"] = email
        if UserModel.objects.filter(email__iexact=email, is_active=True).exists():
            try:
                issue_otp(email, OTPChallenge.Purpose.RESET, client_ip(request))
            except ServiceError as error:
                messages.error(request, str(error))
            else:
                messages.success(request, _("If the account exists, a reset code has been sent."))
        else:
            messages.success(request, _("If the account exists, a reset code has been sent."))
        return redirect("reset_password")
    return render(request, "market/forgot_password.html", {"form": form})


@require_POST
def resend_password_otp(request):
    email = request.session.get("reset_email")
    if not email:
        return redirect("forgot_password")
    if UserModel.objects.filter(email__iexact=email, is_active=True).exists():
        try:
            issue_otp(email, OTPChallenge.Purpose.RESET, client_ip(request))
        except ServiceError as error:
            messages.error(request, str(error))
        else:
            messages.success(request, _("If the account exists, a new reset code has been sent."))
    else:
        messages.success(request, _("If the account exists, a new reset code has been sent."))
    return redirect("reset_password")


@require_http_methods(["GET", "POST"])
def reset_password(request):
    email = request.session.get("reset_email")
    if not email:
        return redirect("forgot_password")
    if request.method == "POST":
        code = request.POST.get("code", "").strip()
        password = request.POST.get("password", "")
        confirm = request.POST.get("password_confirm", "")
        user = UserModel.objects.filter(email__iexact=email, is_active=True).first()
        if len(password) < 10:
            messages.error(request, _("Use a password with at least 10 characters."))
        elif password != confirm:
            messages.error(request, _("Passwords do not match."))
        else:
            try:
                validate_password(password, user)
            except ValidationError as error:
                messages.error(request, _(" ").join(error.messages))
            else:
                if not (len(code) == 6 and code.isdigit()):
                    messages.error(request, _("Enter the six-digit code from your email."))
                elif not user or not verify_otp(email, OTPChallenge.Purpose.RESET, code):
                    status = otp_failure_status(email, OTPChallenge.Purpose.RESET)
                    if status == "expired":
                        messages.error(request, _("That code has expired or was already used. Request a new code."))
                    elif status == "locked":
                        messages.error(request, _("Too many incorrect codes. Request a new code to continue."))
                    else:
                        messages.error(request, _("That code is incorrect. Check it and try again."))
                else:
                    user.set_password(password)
                    user.save(update_fields=["password"])
                    del request.session["reset_email"]
                    messages.success(request, _("Your password was reset. Sign in with the new password."))
                    return redirect("login")
    return render(
        request,
        "market/reset_password.html",
        {"email": email, "code": request.POST.get("code", "")},
    )


def register_roles(request):
    if request.user.is_authenticated:
        return signed_in_destination(request.user)
    roles = [
        (key, label)
        for key, label in User.Role.choices
        if key not in {User.Role.ADMIN, User.Role.AREA_ADMIN}
    ]
    return render(request, "market/register_roles.html", {"roles": roles})


@login_required
def dashboard(request):
    if request.user.account_status != User.AccountStatus.APPROVED:
        return redirect("login")
    if is_super_admin(request.user):
        return redirect("super_admin_dashboard")
    if request.user.role == User.Role.AREA_ADMIN:
        return redirect("area_admin_dashboard")
    return redirect("role_dashboard", role=ROLE_ROUTES.get(request.user.role, "farmer"))


@login_required
def role_dashboard(request, role):
    if request.user.account_status != User.AccountStatus.APPROVED:
        return redirect("login")
    if is_super_admin(request.user):
        return redirect("super_admin_dashboard")
    if request.user.role == User.Role.AREA_ADMIN:
        return redirect("area_admin_dashboard")
    if (
        role not in {ROLE_ROUTES.get(request.user.role), request.user.role}
        or not has_role_access(request.user, request.user.role)
    ):
        raise PermissionDenied
    user = request.user
    EquipmentOrder.objects.filter(
        status=EquipmentOrder.Status.REQUESTED,
        expires_at__lte=timezone.now(),
    ).update(status=EquipmentOrder.Status.EXPIRED)
    TractorEnquiry.objects.filter(
        status=TractorEnquiry.Status.REQUESTED,
        expires_at__lte=timezone.now(),
    ).update(status=TractorEnquiry.Status.EXPIRED)
    available_delivery_area = Q(pk__in=[])
    for district in user.service_area.split(","):
        if district.strip():
            available_delivery_area |= Q(order__listing__district__iexact=district.strip())
    delivery_tasks = DeliveryTask.objects.filter(
        Q(partner=user)
        | (
            Q(
                status=DeliveryTask.Status.OPEN,
                expires_at__gt=timezone.now(),
                partner__isnull=True,
            )
            & available_delivery_area
        )
    )
    tractor_enquiries = TractorEnquiry.objects.filter(
        Q(listing__dealer=user) | Q(farmer=user)
    ).select_related("listing", "listing__dealer", "farmer")
    equipment_orders = EquipmentOrder.objects.filter(
        Q(listing__dealer=user) | Q(buyer=user)
    ).select_related("listing", "listing__dealer", "buyer")
    context = {
        "orders": Order.objects.filter(Q(buyer=user) | Q(seller=user)).select_related(
            "listing", "buyer", "seller"
        )[:8],
        "listings": Listing.objects.filter(seller=user)[:6],
        "tractor_listings": TractorListing.objects.filter(dealer=user),
        "equipment_listings": EquipmentListing.objects.filter(dealer=user),
        "tractor_enquiries": tractor_enquiries,
        "equipment_orders": equipment_orders,
        "jobs": Job.objects.filter(farmer=user).prefetch_related("applications")[:6],
        "applications": JobApplication.objects.filter(worker=user).select_related("job")[:6],
        "vehicles": Vehicle.objects.filter(owner=user)[:6],
        "bookings": VehicleBooking.objects.filter(Q(requester=user) | Q(vehicle__owner=user))
        .select_related("vehicle", "requester")[:6],
        "tasks": delivery_tasks
        .select_related("order", "order__listing", "order__buyer", "order__seller")[:8],
        "driver_profile": DriverProfile.objects.filter(user=user).first(),
        "driver_trips": DriverTrip.objects.filter(
            Q(driver__user=user) | Q(requester=user)
        ).select_related("driver__user", "requester", "vehicle")[:12],
        "driver_earnings": DriverTrip.objects.filter(
            driver__user=user, status=DriverTrip.Status.COMPLETED
        ).aggregate(total=Sum("agreed_earnings"))["total"] or Decimal("0"),
        "lab_profile": LabProfile.objects.filter(user=user).first(),
        "lab_tests": LabTest.objects.filter(lab__user=user).order_by("-created_at")[:8],
        "lab_bookings": LabBooking.objects.filter(
            Q(farmer=user) | Q(lab__user=user)
        ).select_related("farmer", "lab__user", "test").prefetch_related("payments")[:12],
        "lab_earnings": LabBooking.objects.filter(
            lab__user=user, payment_status=Payment.Status.PAID
        ).aggregate(total=Sum("amount"))["total"] or Decimal("0"),
        "notifications": user.notifications.all()[:5],
        "payments": Payment.objects.filter(order__buyer=user).select_related("order")[:8],
        "seller_ledgers": user.ledger_entries.select_related("order", "bulk_order")[:8],
        "seller_balance": user.ledger_entries.aggregate(total=Sum("amount_owed"))["total"] or Decimal("0"),
        "delivery_earnings": user.delivery_tasks.filter(
            status=DeliveryTask.Status.DELIVERED
        ).aggregate(total=Sum("earnings"))["total"]
        or Decimal("0"),
        "pending_licences": UserModel.objects.filter(role=User.Role.PHARMA, licence_verified=False).count()
        if user.is_staff
        else 0,
        "bulk_offers": FarmerOffer.objects.filter(farmer=user).select_related(
            "requirement", "farmer"
        )[:8]
        if user.role == User.Role.FARMER
        else FarmerOffer.objects.filter(requirement__company=user).select_related(
            "requirement", "farmer"
        )[:8]
        if user.role == User.Role.COMPANY
        else FarmerOffer.objects.none(),
        "admin_stats": {
            "users": UserModel.objects.count(),
            "listings": Listing.objects.filter(active=True).count(),
            "orders": Order.objects.count(),
            "paid_volume": Payment.objects.filter(status=Payment.Status.PAID).aggregate(
                total=Sum("amount")
            )["total"]
            or Decimal("0"),
        }
        if user.is_staff
        else {},
        "complaint_status_choices": Complaint.Status.choices,
        "stats": {
            "sales": Order.objects.filter(seller=user).count(),
            "purchases": Order.objects.filter(buyer=user).count(),
            "open_jobs": Job.objects.filter(farmer=user, status=Job.Status.OPEN).count(),
            "unread": user.notifications.filter(read_at__isnull=True).count(),
        },
    }
    context["document_gate"] = document_gate_for(user)
    context["can_create_listings"] = not context["document_gate"]
    return render(request, "market/dashboard.html", context)


def driver_board(request):
    drivers = DriverProfile.objects.filter(
        approved=True,
        is_available=True,
        licence_expiry__gte=timezone.localdate(),
        user__is_active=True,
        user__account_status=User.AccountStatus.APPROVED,
    ).select_related("user")
    district = request.GET.get("district", "").strip()[:80]
    if district:
        drivers = drivers.filter(service_districts__icontains=district)
    return render(request, "market/driver_board.html", {"drivers": drivers, "district": district})


@role_required(User.Role.FARMER, User.Role.VEHICLE)
@require_http_methods(["GET", "POST"])
def driver_trip_request(request, driver_id):
    driver = get_object_or_404(
        DriverProfile.objects.select_related("user"),
        pk=driver_id,
        approved=True,
        is_available=True,
        licence_expiry__gte=timezone.localdate(),
        user__is_active=True,
        user__account_status=User.AccountStatus.APPROVED,
    )
    form = DriverTripRequestForm(
        request.POST if request.method == "POST" else None,
        requester=request.user,
    )
    if request.method == "POST" and form.is_valid():
        trip = form.save(commit=False)
        trip.driver = driver
        trip.requester = request.user
        if trip.pickup_at <= timezone.now():
            form.add_error("pickup_at", _("Choose a future pickup time."))
        elif trip.pickup_district.casefold() not in {
            district.strip().casefold() for district in driver.service_districts.split(",")
        }:
            form.add_error("pickup_district", _("This driver does not serve the selected district."))
        else:
            trip.save()
            notify(driver.user, lambda: f"New trip request from {request.user.get_full_name() or request.user.email}.")
            messages.success(request, _("Trip request sent to the driver."))
            return redirect("dashboard")
    return render(
        request,
        "market/form_page.html",
        {
            "form": form,
            "title": _("Request a trip with %(driver)s")
            % {"driver": driver.user.get_full_name() or _("driver")},
        },
    )


@role_required(User.Role.DRIVER)
@require_POST
def driver_trip_action(request, trip_id):
    trip = get_object_or_404(DriverTrip, pk=trip_id, driver__user=request.user)
    action = request.POST.get("action", "")
    try:
        updated = transition_driver_trip(trip, action, request.user)
    except ValidationError as error:
        messages.error(request, _("; ").join(error.messages))
    else:
        notify(updated.requester, lambda: f"Driver trip request status: {updated.get_status_display()}.")
        messages.success(
            request,
            _("Trip marked %(status)s.") % {"status": updated.get_status_display().lower()},
        )
    return redirect("dashboard")


@role_required(User.Role.DRIVER)
@require_POST
def driver_availability(request):
    profile = get_object_or_404(DriverProfile, user=request.user)
    profile.is_available = request.POST.get("available") == "true"
    profile.save(update_fields=["is_available"])
    messages.success(request, _("Driver availability updated."))
    return redirect("dashboard")


@login_required
@require_GET
def driver_licence_download(request, driver_id):
    profile = get_object_or_404(DriverProfile.objects.select_related("user"), pk=driver_id)
    permitted = (
        request.user.pk == profile.user_id
        or is_super_admin(request.user)
        or (
            request.user.role == User.Role.AREA_ADMIN
            and object_matches_area(request.user, profile.user.district, profile.user.pincode)
        )
    )
    if not permitted:
        raise PermissionDenied
    return _private_cloudinary_download(
        profile.licence_document_id,
        profile.licence_document_format,
        "raw" if profile.licence_document_format == "pdf" else "image",
    )


def lab_board(request):
    labs = filter_document_eligible(LabProfile.objects.filter(
        approved=True,
        user__is_active=True,
        user__account_status=User.AccountStatus.APPROVED,
    ).select_related("user"), "user")
    district = request.GET.get("district", "").strip()[:80]
    category = request.GET.get("category", "")
    if district:
        labs = labs.filter(service_areas__icontains=district)
    tests = filter_document_eligible(
        LabTest.objects.filter(
            lab__approved=True,
            lab__user__is_active=True,
            lab__user__account_status=User.AccountStatus.APPROVED,
            active=True,
            status=Listing.Status.APPROVED,
        ),
        "lab__user",
    )
    if category in LabTest.Category.values:
        tests = tests.filter(category=category)
    return render(
        request,
        "market/lab_board.html",
        {"labs": labs.prefetch_related("tests"), "tests": tests.select_related("lab__user"), "district": district},
    )


@role_required(User.Role.LAB_OWNER)
@require_http_methods(["GET", "POST"])
def lab_test_create(request):
    blocked = require_listing_documents(request)
    if blocked:
        return blocked
    lab = get_object_or_404(LabProfile, user=request.user, approved=True)
    form = LabTestForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        test = form.save(commit=False)
        test.lab = lab
        test.save()
        notify_super_admins(
            lambda: _("A laboratory test is waiting for Super Admin review.")
        )
        notify(
            request.user,
            lambda: _("Your laboratory test was submitted for Super Admin review."),
            "/dashboard/",
        )
        messages.success(request, _("Laboratory test and price added."))
        return redirect("dashboard")
    return render(request, "market/form_page.html", {"form": form, "title": _("Add a laboratory test")})


@role_required(User.Role.FARMER)
@require_http_methods(["GET", "POST"])
def lab_booking_create(request, test_id):
    test = get_object_or_404(
        filter_document_eligible(
            LabTest.objects.select_related("lab__user"),
            "lab__user",
        ),
        pk=test_id,
        active=True,
        status=Listing.Status.APPROVED,
        lab__approved=True,
        lab__user__is_active=True,
        lab__user__account_status=User.AccountStatus.APPROVED,
    )
    form = LabBookingForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                locked_lab = LabProfile.objects.select_for_update().get(pk=test.lab_id)
                active_statuses = [
                    LabBooking.Status.REQUESTED,
                    LabBooking.Status.CONFIRMED,
                    LabBooking.Status.SAMPLE_RECEIVED,
                    LabBooking.Status.PROCESSING,
                    LabBooking.Status.REPORT_READY,
                ]
                active_count = LabBooking.objects.filter(
                    lab=locked_lab,
                    status__in=active_statuses,
                    expires_at__gt=timezone.now(),
                ).count()
                if active_count >= 10:
                    raise ValidationError(_("This laboratory has reached its limit of 10 active requests."))
                booking = form.save(commit=False)
                booking.farmer = request.user
                booking.lab = locked_lab
                booking.test = test
                booking.amount = test.price
                booking.save()
        except ValidationError as error:
            form.add_error(None, error)
            return render(
                request,
                "market/form_page.html",
                {
                    "form": form,
                    "title": _("Book %(test)s · ₹%(price)s") % {"test": test.name, "price": test.price},
                },
            )
        notify(test.lab.user, lambda: f"New laboratory booking for {test.name}.")
        if booking.payment_method == LabBooking.PaymentMethod.RAZORPAY:
            try:
                payment = create_lab_razorpay_order(booking)
            except (
                ServiceError,
                razorpay.errors.BadRequestError,
                razorpay.errors.GatewayError,
                razorpay.errors.ServerError,
            ) as error:
                logger.exception("Could not create Razorpay order for lab booking %s", booking.pk)
                messages.error(request, str(error))
                return redirect("dashboard")
            return render(
                request,
                "market/lab_payment_checkout.html",
                {"booking": booking, "payment": payment, "razorpay_key": settings.RAZORPAY_KEY_ID},
            )
        messages.success(request, _("Laboratory booking requested. Pay cash at the lab."))
        return redirect("dashboard")
    return render(
        request,
        "market/form_page.html",
        {
            "form": form,
            "title": _("Book %(test)s · ₹%(price)s") % {"test": test.name, "price": test.price},
        },
    )


@role_required(User.Role.LAB_OWNER)
@require_POST
def lab_booking_update(request, booking_id):
    booking = get_object_or_404(
        LabBooking.objects.select_related("farmer", "lab__user", "test"),
        pk=booking_id,
        lab__user=request.user,
    )
    action = request.POST.get("action", "")
    if (
        booking.status == LabBooking.Status.REQUESTED
        and booking.expires_at <= timezone.now()
    ):
        booking.status = LabBooking.Status.CANCELLED
        booking.save(update_fields=["status", "updated_at"])
        messages.error(request, _("This unaccepted laboratory request has expired."))
        return redirect("dashboard")
    if action == "cash_paid":
        if booking.payment_method != LabBooking.PaymentMethod.COD:
            raise PermissionDenied
        booking.payment_status = Payment.Status.PAID
        booking.save(update_fields=["payment_status", "updated_at"])
        notify(booking.farmer, lambda: f"Cash payment recorded for laboratory booking #{booking.pk}.")
        messages.success(request, _("Cash payment recorded."))
        return redirect("dashboard")
    transitions = {
        LabBooking.Status.REQUESTED: LabBooking.Status.CONFIRMED,
        LabBooking.Status.CONFIRMED: LabBooking.Status.SAMPLE_RECEIVED,
        LabBooking.Status.SAMPLE_RECEIVED: LabBooking.Status.PROCESSING,
    }
    if transitions.get(booking.status) != action:
        raise PermissionDenied
    booking.status = action
    booking.sample_status = booking.get_status_display()
    booking.save(update_fields=["status", "sample_status", "updated_at"])
    notify(booking.farmer, lambda: f"Laboratory booking #{booking.pk}: {booking.get_status_display()}.")
    messages.success(request, _("Sample status updated."))
    return redirect("dashboard")


@role_required(User.Role.LAB_OWNER)
@require_POST
def lab_report_upload_signature(request, booking_id):
    booking = get_object_or_404(
        LabBooking.objects.select_related("lab"),
        pk=booking_id,
        lab__user=request.user,
    )
    try:
        signature = create_lab_report_upload_signature(request.user, booking)
    except (ServiceError, ValidationError) as error:
        return JsonResponse({"error": str(error)}, status=400)
    return JsonResponse(signature)


@role_required(User.Role.LAB_OWNER)
@require_POST
def lab_report_submit(request, booking_id):
    booking = get_object_or_404(
        LabBooking.objects.select_related("lab", "farmer"),
        pk=booking_id,
        lab__user=request.user,
        status=LabBooking.Status.PROCESSING,
    )
    form = LabReportForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Upload a PDF report before submitting."))
        return redirect("dashboard")
    folder = f"innovatefarmeasy360/lab-reports/{booking.lab_id}/{booking.pk}"
    try:
        asset = validate_private_upload(
            form.cleaned_data["public_id"],
            folder,
            form.cleaned_data["file_format"],
            {"pdf"},
        )
        report, created = LabReport.objects.get_or_create(
            booking=booking,
            defaults={"public_id": asset["public_id"], "file_format": asset["format"].lower()},
        )
        if not created:
            raise ValidationError(_("A report has already been submitted for this booking."))
    except (ServiceError, ValidationError, IntegrityError) as error:
        messages.error(request, str(error))
    else:
        booking.status = LabBooking.Status.REPORT_READY
        booking.sample_status = "Report ready"
        booking.save(update_fields=["status", "sample_status", "updated_at"])
        notify(booking.farmer, lambda: f"The report for laboratory booking #{booking.pk} is ready.")
        messages.success(request, _("Private report submitted to the farmer."))
    return redirect("dashboard")


@require_POST
@login_required
def lab_booking_complete(request, booking_id):
    booking = get_object_or_404(
        LabBooking,
        pk=booking_id,
        farmer=request.user,
        status=LabBooking.Status.REPORT_READY,
    )
    booking.status = LabBooking.Status.COMPLETED
    booking.save(update_fields=["status", "updated_at"])
    notify(booking.lab.user, lambda: f"Laboratory booking #{booking.pk} was completed by the farmer.")
    messages.success(request, _("Laboratory service marked complete."))
    return redirect("dashboard")


@login_required
@require_GET
def lab_report_download(request, report_id):
    report = get_object_or_404(
        LabReport.objects.select_related("booking__farmer", "booking__lab__user"),
        pk=report_id,
    )
    if not (
        request.user.pk == report.booking.farmer_id
        or request.user.pk == report.booking.lab.user_id
        or is_super_admin(request.user)
    ):
        raise PermissionDenied
    return _private_cloudinary_download(report.public_id, report.file_format, "raw")


def _private_cloudinary_download(public_id, file_format, resource_type):
    if not settings.CLOUDINARY_URL:
        return HttpResponse("Private file downloads are temporarily unavailable.", status=503)
    import cloudinary
    import cloudinary.utils

    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        return HttpResponse("Private file downloads are temporarily unavailable.", status=503)
    url = cloudinary.utils.private_download_url(
        public_id,
        file_format,
        resource_type=resource_type,
        type="authenticated",
        expires_at=int((timezone.now() + timedelta(minutes=5)).timestamp()),
        attachment=True,
        secure=True,
    )
    return redirect(url)


@login_required
@require_http_methods(["GET", "POST"])
def complaint_create(request):
    form = ComplaintForm(
        request.POST if request.method == "POST" else None,
        initial={"district": request.user.district, "pincode": request.user.pincode},
    )
    if request.method == "POST" and form.is_valid():
        complaint = form.save(commit=False)
        complaint.submitted_by = request.user
        complaint.district = request.user.district
        complaint.pincode = request.user.pincode
        complaint.save()
        messages.success(request, _("Your complaint has been submitted."))
        return redirect("complaint_create")
    complaints = Complaint.objects.filter(submitted_by=request.user)[:10]
    return render(request, "market/complaints.html", {"form": form, "complaints": complaints})


@login_required
def area_admin_dashboard(request):
    scopes = area_admin_scopes(request.user)
    search = request.GET.get("q", "").strip()
    user_status = request.GET.get("user_status", "")
    user_queryset = UserModel.objects.filter(area_scope_query(scopes)).exclude(
        role__in=[User.Role.ADMIN, User.Role.AREA_ADMIN]
    ).order_by("email") if area_admin_can(request.user, "users") else UserModel.objects.none()
    pending_user_count = user_queryset.filter(
        account_status=User.AccountStatus.PENDING,
    ).count()
    area_user_count = user_queryset.count()
    if user_status in User.AccountStatus.values:
        user_queryset = user_queryset.filter(account_status=user_status)
    if search:
        user_queryset = user_queryset.filter(
            Q(email__icontains=search)
            | Q(first_name__icontains=search)
            | Q(last_name__icontains=search)
            | Q(district__icontains=search)
            | Q(pincode__icontains=search)
        )
    users = Paginator(user_queryset, 25).get_page(request.GET.get("page"))
    documents = VerificationDocument.objects.filter(
        area_scope_query(scopes, "user__district", "user__pincode")
    ).select_related("user") if area_admin_can(request.user, "documents") else VerificationDocument.objects.none()
    listings = Listing.objects.filter(
        area_scope_query(scopes, "seller__district", "seller__pincode")
    ).select_related("seller") if area_admin_can(request.user, "listings") else Listing.objects.none()
    tractor_dealer_listings = TractorListing.objects.filter(
        area_scope_query(scopes, "district", "dealer__pincode")
    ).select_related("dealer") if area_admin_can(request.user, "listings") else TractorListing.objects.none()
    equipment_dealer_listings = EquipmentListing.objects.filter(
        area_scope_query(scopes, "district", "dealer__pincode")
    ).select_related("dealer") if area_admin_can(request.user, "listings") else EquipmentListing.objects.none()
    vehicles = Vehicle.objects.filter(
        area_scope_query(scopes, "district", "owner__pincode")
    ).select_related("owner") if area_admin_can(request.user, "listings") else Vehicle.objects.none()
    complaints = Complaint.objects.filter(area_scope_query(scopes)).select_related(
        "submitted_by")[:40] if area_admin_can(request.user, "complaints") else Complaint.objects.none()
    drivers = DriverProfile.objects.filter(
        area_scope_query(scopes, "user__district", "user__pincode")
    ).select_related("user").order_by("user__email") if area_admin_can(request.user, "professionals") else DriverProfile.objects.none()
    labs = LabProfile.objects.filter(
        area_scope_query(scopes, "user__district", "user__pincode")
    ).select_related("user").order_by("user__email") if area_admin_can(request.user, "professionals") else LabProfile.objects.none()
    orders = Order.objects.filter(
        area_scope_query(scopes, "listing__district", "buyer__pincode")
        | area_scope_query(scopes, "listing__district", "seller__pincode")
    ).select_related("listing", "buyer", "seller") if area_admin_can(request.user, "orders") else Order.objects.none()
    if search:
        documents = documents.filter(
            Q(user__email__icontains=search)
            | Q(user__first_name__icontains=search)
            | Q(brand_name__icontains=search)
        )
        listings = listings.filter(
            Q(title__icontains=search)
            | Q(seller__email__icontains=search)
            | Q(district__icontains=search)
        )
        tractor_dealer_listings = tractor_dealer_listings.filter(
            Q(brand__icontains=search)
            | Q(model_name__icontains=search)
            | Q(dealer__email__icontains=search)
        )
        equipment_dealer_listings = equipment_dealer_listings.filter(
            Q(model_name__icontains=search)
            | Q(dealer__email__icontains=search)
        )
        vehicles = vehicles.filter(
            Q(vehicle_type__icontains=search)
            | Q(registration_number__icontains=search)
            | Q(owner__email__icontains=search)
        )
        orders = orders.filter(
            Q(listing__title__icontains=search)
            | Q(buyer__email__icontains=search)
            | Q(seller__email__icontains=search)
        )
    document_count = documents.count()
    listing_count = (
        listings.count()
        + tractor_dealer_listings.count()
        + equipment_dealer_listings.count()
        + vehicles.count()
    )
    order_count = orders.count()
    documents = Paginator(documents.order_by("-submitted_at"), 25).get_page(request.GET.get("document_page"))
    listings = Paginator(listings.order_by("-created_at"), 25).get_page(request.GET.get("listing_page"))
    tractor_dealer_listings = Paginator(
        tractor_dealer_listings.order_by("-created_at"), 25
    ).get_page(request.GET.get("tractor_page"))
    equipment_dealer_listings = Paginator(
        equipment_dealer_listings.order_by("-created_at"), 25
    ).get_page(request.GET.get("equipment_page"))
    vehicles = Paginator(vehicles.order_by("pk"), 25).get_page(request.GET.get("vehicle_page"))
    orders = Paginator(orders.order_by("-created_at"), 25).get_page(request.GET.get("order_page"))
    return render(
        request,
        "market/area_admin_dashboard.html",
        {
            "areas": scopes,
            "users": users,
            "search": search,
            "user_status": user_status,
            "account_status_choices": User.AccountStatus.choices,
            "pending_user_count": pending_user_count,
            "user_count": area_user_count,
            "document_count": document_count,
            "listing_count": listing_count,
            "order_count": order_count,
            "documents": documents,
            "listings": listings,
            "tractor_dealer_listings": tractor_dealer_listings,
            "equipment_dealer_listings": equipment_dealer_listings,
            "vehicles": vehicles,
            "complaints": complaints,
            "drivers": drivers,
            "labs": labs,
            "orders": orders,
            "area_permissions": {
                capability: area_admin_can(request.user, capability)
                for capability in (
                    "users", "documents", "listings", "professionals",
                    "complaints", "orders", "videos",
                )
            },
            "complaint_status_choices": Complaint.Status.choices,
        },
    )


def admin_editable_listing(user, listing_id):
    listings = Listing.objects.select_related("seller")
    if is_super_admin(user):
        return get_object_or_404(listings, pk=listing_id)
    if user.role != User.Role.AREA_ADMIN or not area_admin_can(user, "listings"):
        raise PermissionDenied
    scopes = area_admin_scopes(user)
    return get_object_or_404(
        listings.filter(
            area_scope_query(scopes, "seller__district", "seller__pincode")
        ),
        pk=listing_id,
    )


@role_required(User.Role.AREA_ADMIN)
def area_admin_record_detail(request, kind, object_id):
    scopes = area_admin_scopes(request.user)
    pending_listing_changes = []
    can_edit_listing = False
    if kind == "document" and area_admin_can(request.user, "documents"):
        item = get_object_or_404(
            VerificationDocument.objects.select_related("user").filter(
                area_scope_query(scopes, "user__district", "user__pincode")
            ),
            pk=object_id,
        )
        item_user = item.user
        details = [
            (_("Owner"), item.user.get_full_name() or item.user.email),
            (_("Email"), item.user.email),
            (_("Document type"), item.get_kind_display()),
            (_("Brand"), item.brand_name),
            (_("Status"), item.get_status_display()),
            (_("Submitted"), item.submitted_at),
            (_("Review note"), item.review_note),
        ]
    elif kind == "listing" and area_admin_can(request.user, "listings"):
        item = get_object_or_404(
            Listing.objects.select_related("seller").filter(
                area_scope_query(scopes, "seller__district", "seller__pincode")
            ),
            pk=object_id,
        )
        can_edit_listing = not bool(item.pending_changes)
        item_user = item.seller
        details = [
            (_("Owner"), item.seller.email),
            (_("Title"), item.title),
            (_("Category"), item.get_category_display()),
            (_("Description"), item.description),
            (_("Price"), item.price),
            (_("Quantity"), item.quantity),
            (_("District"), item.district),
            (_("Status"), item.get_status_display()),
            (_("Review reason"), item.review_reason),
        ]
        if item.pending_changes:
            pending_listing_changes = [
                (_(field_name.replace("_", " ").title()), value)
                for field_name, value in item.pending_changes.items()
                if field_name != "_base_quantity"
            ]
    elif kind == "tractor" and area_admin_can(request.user, "listings"):
        item = get_object_or_404(
            TractorListing.objects.select_related("dealer").filter(
                area_scope_query(scopes, "district", "dealer__pincode")
            ),
            pk=object_id,
        )
        item_user = item.dealer
        details = [
            (_("Dealer"), item.dealer.email),
            (_("Brand and model"), f"{item.brand} {item.model_name}"),
            (_("Horsepower"), item.horsepower),
            (_("Year"), item.year),
            (_("Condition"), item.get_condition_display()),
            (_("Price"), item.price),
            (_("Stock"), item.stock),
            (_("District"), item.district),
            (_("Status"), item.get_status_display()),
            (_("Review reason"), item.review_reason),
        ]
    elif kind == "equipment" and area_admin_can(request.user, "listings"):
        item = get_object_or_404(
            EquipmentListing.objects.select_related("dealer").filter(
                area_scope_query(scopes, "district", "dealer__pincode")
            ),
            pk=object_id,
        )
        item_user = item.dealer
        details = [
            (_("Dealer"), item.dealer.email),
            (_("Category"), item.get_category_display()),
            (_("Brand and model"), f"{item.brand} {item.model_name}"),
            (_("Specifications"), item.specifications),
            (_("Price"), item.price),
            (_("Stock"), item.stock),
            (_("District"), item.district),
            (_("Status"), item.get_status_display()),
            (_("Review reason"), item.review_reason),
        ]
    elif kind == "vehicle" and area_admin_can(request.user, "listings"):
        item = get_object_or_404(
            Vehicle.objects.select_related("owner").filter(
                area_scope_query(scopes, "district", "owner__pincode")
            ),
            pk=object_id,
        )
        item_user = item.owner
        details = [
            (_("Owner"), item.owner.email),
            (_("Vehicle"), f"{item.vehicle_type} · {item.registration_number}"),
            (_("Capacity"), item.capacity_kg),
            (_("Rate per km"), item.rate_per_km),
            (_("Insurance expiry"), item.insurance_expiry),
            (_("PUC expiry"), item.puc_expiry),
            (_("District"), item.district),
            (_("Status"), item.get_status_display()),
            (_("Review reason"), item.review_reason),
        ]
    elif kind == "order" and area_admin_can(request.user, "orders"):
        item = get_object_or_404(
            Order.objects.select_related("listing", "buyer", "seller").filter(
                area_scope_query(scopes, "listing__district", "buyer__pincode")
                | area_scope_query(scopes, "listing__district", "seller__pincode")
            ),
            pk=object_id,
        )
        item_user = item.seller
        details = [
            (_("Order"), f"#{item.pk} · {item.listing_title}"),
            (_("Buyer"), item.buyer.email),
            (_("Seller"), item.seller.email),
            (_("Quantity"), item.quantity),
            (_("Total"), item.total),
            (_("Status"), item.get_status_display()),
            (_("District"), item.listing_district),
            (_("Created"), item.created_at),
        ]
    else:
        raise Http404
    photos = getattr(item, "photos", [])
    review_history = AdminAuditLog.objects.filter(
        target_type=item.__class__.__name__,
        target_id=str(item.pk),
    ).select_related("actor")
    if kind != "listing":
        review_history = review_history[:25]
    return render(
        request,
        "market/area_admin_item_detail.html",
        {
            "item": item,
            "item_kind": kind,
            "item_user": item_user,
            "details": details,
            "pending_listing_changes": pending_listing_changes,
            "photos": photos if isinstance(photos, list) else [],
            "review_history": review_history,
            "can_edit_listing": can_edit_listing,
            "pending_listing_actor": (item.pending_actor or item.seller) if kind == "listing" else None,
            "pending_listing_submitted_at": item.pending_submitted_at if kind == "listing" else None,
            "pending_listing_reason": item.pending_reason if kind == "listing" else "",
        },
    )


@role_required(User.Role.AREA_ADMIN)
def area_admin_user_action(request, user_id):
    if not area_admin_can(request.user, "users"):
        raise PermissionDenied
    scopes = area_admin_scopes(request.user)
    target = get_object_or_404(UserModel.objects.filter(area_scope_query(scopes)), pk=user_id)
    if target.pk == request.user.pk or target.is_staff or target.role in {User.Role.ADMIN, User.Role.AREA_ADMIN}:
        raise PermissionDenied
    available_actions = {
        User.AccountStatus.PENDING: [
            ("approve", _("Approve")),
            ("reject", _("Reject")),
            ("suspend", _("Suspend")),
        ],
        User.AccountStatus.APPROVED: [("suspend", _("Suspend"))],
        User.AccountStatus.SUSPENDED: [("restore", _("Restore"))],
    }.get(target.account_status, [])
    review_history = AdminAuditLog.objects.filter(
        target_type=target.__class__.__name__,
        target_id=str(target.pk),
    ).select_related("actor")[:25]
    if request.method == "GET":
        form = AdminReviewForm(initial={"expected_status": target.account_status})
        form.fields["action"].choices = available_actions
        return render(
            request,
            "market/area_admin_user_detail.html",
            {
                "target": target,
                "documents": target.verification_documents.order_by("-submitted_at"),
                "review_history": review_history,
                "form": form,
                "decision_available": bool(available_actions),
            },
        )
    if request.method != "POST":
        return HttpResponseBadRequest()
    form = AdminReviewForm(request.POST, initial={"expected_status": target.account_status})
    form.fields["action"].choices = available_actions
    if not form.is_valid():
        return render(
            request,
            "market/area_admin_user_detail.html",
            {
                "target": target,
                "documents": target.verification_documents.order_by("-submitted_at"),
                "review_history": review_history,
                "form": form,
                "decision_available": bool(available_actions),
            },
        )
    action = form.cleaned_data["action"]
    reason = form.cleaned_data.get("reason", "").strip()
    if action not in {"approve", "reject", "suspend", "restore"}:
        raise PermissionDenied
    with transaction.atomic():
        locked = UserModel.objects.select_for_update().get(pk=target.pk)
        previous_status = locked.account_status
        if form.cleaned_data["expected_status"] != previous_status:
            raise PermissionDenied(
                _("This account has already received a decision. Reload and review its current status."))
        if action in {"approve", "reject"} and previous_status != User.AccountStatus.PENDING:
            raise PermissionDenied(_("Only a pending account can be approved or rejected."))
        if action in {"approve", "restore"} and not locked.email_verified:
            raise PermissionDenied(_("Only an email-verified pending account can be approved."))
        if action == "restore" and previous_status != User.AccountStatus.SUSPENDED:
            raise PermissionDenied
        if action == "suspend" and previous_status not in {
            User.AccountStatus.PENDING,
            User.AccountStatus.APPROVED,
        }:
            raise PermissionDenied
        status = {
            "approve": User.AccountStatus.APPROVED,
            "restore": User.AccountStatus.APPROVED,
            "reject": User.AccountStatus.REJECTED,
            "suspend": User.AccountStatus.SUSPENDED,
        }[action]
        changed = UserModel.objects.filter(
            pk=locked.pk,
            account_status=previous_status,
        ).update(
            account_status=status,
            status_reason="" if status == User.AccountStatus.APPROVED else reason,
            is_active=status == User.AccountStatus.APPROVED,
        )
        if changed != 1:
            raise PermissionDenied
        locked.refresh_from_db()
        locked.save(update_fields=["account_status", "status_reason", "is_active"])
        record_admin_action(
            request.user, f"user_{action}", locked,
            f"Area Administrator {action}d user {locked.email}", request,
            {"reason": reason},
        )
    if locked.account_status in {User.AccountStatus.REJECTED, User.AccountStatus.SUSPENDED}:
        invalidate_user_sessions(locked)
    notify(
        locked,
        lambda: _(
            "Your account was %(status)s by the area administrator. %(reason)s"
        ) % {
            "status": locked.get_account_status_display(),
            "reason": locked.status_reason,
        },
        "/login/",
        include_support_contact=True,
    )
    if locked.account_status == User.AccountStatus.APPROVED:
        notify_professional_review(locked)
    return redirect("area_admin_dashboard")


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_document_action(request, document_id):
    raise PermissionDenied


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_listing_action(request, listing_id):
    raise PermissionDenied


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_dealer_listing_action(request, kind, listing_id):
    raise PermissionDenied


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_vehicle_action(request, vehicle_id):
    raise PermissionDenied


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_professional_action(request, user_id):
    raise PermissionDenied


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_complaint_action(request, complaint_id):
    if not area_admin_can(request.user, "complaints"):
        raise PermissionDenied
    scopes = area_admin_scopes(request.user)
    complaint = get_object_or_404(Complaint.objects.filter(area_scope_query(scopes)), pk=complaint_id)
    form = ComplaintActionForm(request.POST, instance=complaint)
    if form.is_valid():
        updated = form.save(commit=False)
        if updated.status == Complaint.Status.ESCALATED:
            updated.escalated = True
            updated.assigned_admin = None
        else:
            updated.assigned_admin = request.user
        updated.save()
        record_admin_action(request.user, "complaint_updated", complaint,
                            f"Area admin updated complaint #{complaint.pk}", request)
        notify(
            complaint.submitted_by,
            lambda: f"Your complaint '{complaint.subject}' status is {complaint.get_status_display()}.",
        )
    else:
        messages.error(request, _("Enter a valid complaint status and note."))
    return redirect("area_admin_dashboard")


@login_required
@require_POST
def super_admin_complaint_action(request, complaint_id):
    require_super_admin(request.user)
    complaint = get_object_or_404(Complaint, pk=complaint_id)
    status = request.POST.get("status")
    note = request.POST.get("resolution_note", "").strip()
    if status not in Complaint.Status.values or len(note) > 4000:
        messages.error(request, _("Choose a valid complaint status and note."))
        return redirect("super_admin_dashboard")
    complaint.status = status
    complaint.resolution_note = note
    complaint.escalated = status == Complaint.Status.ESCALATED
    complaint.assigned_admin = None
    complaint.save(update_fields=["status", "resolution_note", "escalated", "assigned_admin", "updated_at"])
    record_admin_action(request.user, "complaint_managed", complaint,
                        f"Super Admin updated complaint #{complaint.pk}", request)
    notify(
        complaint.submitted_by,
        lambda: f"Your complaint '{complaint.subject}' status is {complaint.get_status_display()}.",
    )
    return redirect("super_admin_dashboard")


@login_required
def super_admin_dashboard(request):
    require_super_admin(request.user)
    search = request.GET.get("q", "").strip()
    user_status = request.GET.get("user_status", "")
    listing_status = request.GET.get("listing_status", "")
    order_status = request.GET.get("order_status", "")
    all_users = UserModel.objects.exclude(
        role__in=[User.Role.ADMIN, User.Role.AREA_ADMIN]
    ).order_by("email")
    if user_status in User.AccountStatus.values:
        all_users = all_users.filter(account_status=user_status)
    if search:
        all_users = all_users.filter(
            Q(email__icontains=search)
            | Q(first_name__icontains=search)
            | Q(last_name__icontains=search)
            | Q(district__icontains=search)
            | Q(pincode__icontains=search)
        )
    all_users = Paginator(all_users, 25).get_page(request.GET.get("all_user_page"))
    pending_users = UserModel.objects.filter(
        account_status__in=[
            User.AccountStatus.PENDING,
            User.AccountStatus.REJECTED,
            User.AccountStatus.SUSPENDED,
        ]
    ).exclude(role__in=[User.Role.ADMIN, User.Role.AREA_ADMIN]).exclude(
        _area_admin_coverage_query("users")
    )
    if search:
        pending_users = pending_users.filter(
            Q(email__icontains=search)
            | Q(first_name__icontains=search)
            | Q(last_name__icontains=search)
            | Q(district__icontains=search)
            | Q(pincode__icontains=search)
        )
    pending_users = Paginator(pending_users.order_by("email"), 25).get_page(
        request.GET.get("user_page")
    )
    applications = AreaAdminApplication.objects.filter(
        status=AreaAdminApplication.Status.PENDING,
        email_verified=True,
    ).select_related("user")
    if search:
        applications = applications.filter(
            Q(user__email__icontains=search)
            | Q(user__first_name__icontains=search)
            | Q(user__last_name__icontains=search)
        )
    documents = VerificationDocument.objects.filter(
        status=VerificationDocument.Status.PENDING
    ).select_related("user")
    approved_documents = VerificationDocument.objects.filter(
        status=VerificationDocument.Status.VERIFIED
    ).select_related("user")
    listings = Listing.objects.filter(
        Q(status=Listing.Status.PENDING) | ~Q(pending_changes={})
    ).select_related("seller", "pending_actor")
    all_listings = Listing.objects.select_related("seller").order_by("-created_at")
    orders = Order.objects.select_related("listing", "buyer", "seller").order_by("-created_at")
    if listing_status in Listing.Status.values:
        all_listings = all_listings.filter(status=listing_status)
    if order_status in Order.Status.values:
        orders = orders.filter(status=order_status)
    vehicles = Vehicle.objects.filter(status=Vehicle.Status.PENDING).select_related("owner")
    tractors = TractorListing.objects.filter(status=Listing.Status.PENDING).select_related("dealer")
    equipment = EquipmentListing.objects.filter(status=Listing.Status.PENDING).select_related("dealer")
    lab_tests = LabTest.objects.filter(status=Listing.Status.PENDING).select_related("lab__user")
    driver_profiles = DriverProfile.objects.filter(
        approved=False,
        user__account_status=User.AccountStatus.APPROVED,
    ).select_related("user").order_by("user__email")
    lab_profiles = LabProfile.objects.filter(
        approved=False,
        user__account_status=User.AccountStatus.APPROVED,
    ).select_related("user").order_by("user__email")
    if search:
        all_listings = all_listings.filter(
            Q(title__icontains=search)
            | Q(seller__email__icontains=search)
            | Q(district__icontains=search)
        )
        orders = orders.filter(
            Q(listing__title__icontains=search)
            | Q(buyer__email__icontains=search)
            | Q(seller__email__icontains=search)
            | Q(listing__district__icontains=search)
        )
        documents = documents.filter(
            Q(user__email__icontains=search) | Q(brand_name__icontains=search)
        )
        approved_documents = approved_documents.filter(
            Q(user__email__icontains=search) | Q(brand_name__icontains=search)
        )
        listings = listings.filter(Q(title__icontains=search) | Q(seller__email__icontains=search))
        vehicles = vehicles.filter(
            Q(vehicle_type__icontains=search)
            | Q(registration_number__icontains=search)
            | Q(owner__email__icontains=search)
        )
        tractors = tractors.filter(
            Q(brand__icontains=search) | Q(model_name__icontains=search) | Q(dealer__email__icontains=search)
        )
        equipment = equipment.filter(
            Q(brand__icontains=search) | Q(model_name__icontains=search) | Q(dealer__email__icontains=search)
        )
        lab_tests = lab_tests.filter(Q(name__icontains=search) | Q(lab__lab_name__icontains=search))
        driver_profiles = driver_profiles.filter(
            Q(user__email__icontains=search)
            | Q(licence_number__icontains=search)
            | Q(user__district__icontains=search)
        )
        lab_profiles = lab_profiles.filter(
            Q(user__email__icontains=search)
            | Q(lab_name__icontains=search)
            | Q(registration_number__icontains=search)
        )
    admins = list(
        UserModel.objects.filter(role=User.Role.AREA_ADMIN)
        .prefetch_related("area_assignments__area")
    )
    permission_labels = dict(AdminInvitationForm.permission_choices)
    for administrator in admins:
        for assignment in administrator.area_assignments.all():
            permissions = assignment.permissions if isinstance(assignment.permissions, list) else []
            assignment.permission_labels = [
                permission_labels[permission]
                for permission in permissions
                if permission in permission_labels
            ]
    return render(
        request,
        "market/super_admin_dashboard.html",
        {
            "invite_form": AdminInvitationForm(),
            "area_form": AreaScopeForm(),
            "reassignment_form": AdminReassignmentForm(),
            "admins": admins,
            "search": search,
            "user_status": user_status,
            "listing_status": listing_status,
            "order_status": order_status,
            "account_status_choices": User.AccountStatus.choices,
            "listing_status_choices": Listing.Status.choices,
            "order_status_choices": Order.Status.choices,
            "all_users": all_users,
            "pending_users": pending_users,
            "area_admin_applications": Paginator(applications.order_by("-created_at"), 25).get_page(
                request.GET.get("application_page")
            ),
            "pending_documents": Paginator(documents.order_by("-submitted_at"), 25).get_page(
                request.GET.get("document_page")
            ),
            "approved_documents": Paginator(
                approved_documents.order_by("-reviewed_at", "-submitted_at"), 25
            ).get_page(request.GET.get("approved_document_page")),
            "pending_listings": Paginator(listings.order_by("-created_at"), 25).get_page(
                request.GET.get("listing_page")
            ),
            "all_listings": Paginator(all_listings, 25).get_page(
                request.GET.get("product_page")
            ),
            "orders": Paginator(orders, 25).get_page(request.GET.get("order_page")),
            "pending_vehicles": Paginator(vehicles.order_by("-pk"), 25).get_page(
                request.GET.get("vehicle_page")
            ),
            "pending_tractors": Paginator(tractors.order_by("-created_at"), 25).get_page(
                request.GET.get("tractor_page")
            ),
            "pending_equipment": Paginator(equipment.order_by("-created_at"), 25).get_page(
                request.GET.get("equipment_page")
            ),
            "pending_lab_tests": Paginator(lab_tests.order_by("-created_at"), 25).get_page(
                request.GET.get("lab_page")
            ),
            "pending_driver_profiles": Paginator(driver_profiles, 25).get_page(
                request.GET.get("driver_page")
            ),
            "pending_lab_profiles": Paginator(lab_profiles, 25).get_page(
                request.GET.get("lab_profile_page")
            ),
            "areas": ServiceArea.objects.order_by("district", "pincode"),
            "complaints": Complaint.objects.select_related("submitted_by")[:20],
            "audit_logs": AdminAuditLog.objects.select_related("actor")[:50],
            "complaint_status_choices": Complaint.Status.choices,
            "stats": {
                "users": UserModel.objects.count(),
                "pending_users": UserModel.objects.filter(
                    account_status__in=[
                        User.AccountStatus.PENDING,
                        User.AccountStatus.REJECTED,
                        User.AccountStatus.SUSPENDED,
                    ]
                ).exclude(role__in=[User.Role.ADMIN, User.Role.AREA_ADMIN]).count(),
                "area_admin_applications": AreaAdminApplication.objects.filter(
                    status=AreaAdminApplication.Status.PENDING,
                    email_verified=True,
                ).count(),
                "pending_assets": (
                    VerificationDocument.objects.filter(status=VerificationDocument.Status.PENDING).count()
                    + Listing.objects.filter(
                        Q(status=Listing.Status.PENDING) | ~Q(pending_changes={})
                    ).count()
                    + Vehicle.objects.filter(status=Vehicle.Status.PENDING).count()
                    + TractorListing.objects.filter(status=Listing.Status.PENDING).count()
                    + EquipmentListing.objects.filter(status=Listing.Status.PENDING).count()
                    + LabTest.objects.filter(status=Listing.Status.PENDING).count()
                    + DriverProfile.objects.filter(
                        approved=False,
                        user__account_status=User.AccountStatus.APPROVED,
                    ).count()
                    + LabProfile.objects.filter(
                        approved=False,
                        user__account_status=User.AccountStatus.APPROVED,
                    ).count()
                ),
                "complaints": Complaint.objects.count(),
                "open_complaints": Complaint.objects.exclude(status=Complaint.Status.RESOLVED).count(),
                "payments": Payment.objects.filter(status=Payment.Status.PAID).count()
                + LabPayment.objects.filter(status=Payment.Status.PAID).count(),
            },
        },
    )


@login_required
def super_admin_review(request, kind, object_id):
    require_super_admin(request.user)
    pending_listing_changes = []
    pending_listing_media = []
    current_listing_media = []
    pending_listing_actor = None
    pending_listing_reason = ""
    pending_listing_submitted_at = None
    if kind == "area-admin-application":
        item = get_object_or_404(
            AreaAdminApplication.objects.select_related("user"),
            pk=object_id,
            status=AreaAdminApplication.Status.PENDING,
            email_verified=True,
        )
        item_user = item.user
    else:
        review_models = {
            "user": (
                UserModel,
                {"role__in": [role for role, _ in User.Role.choices if role not in {
                    User.Role.ADMIN, User.Role.AREA_ADMIN}]},
            ),
            "document": (VerificationDocument, {}),
            "listing": (Listing, {}),
            "vehicle": (Vehicle, {}),
            "tractor": (TractorListing, {}),
            "equipment": (EquipmentListing, {}),
            "lab-test": (LabTest, {}),
            "driver-profile": (DriverProfile, {}),
            "lab-profile": (LabProfile, {}),
            "order": (Order, {}),
        }
        if kind not in review_models:
            raise Http404
        model, filters = review_models[kind]
        item = get_object_or_404(model, pk=object_id, **filters)
        item_user = (
            item.user if kind in {"document", "driver-profile", "lab-profile"}
            else item.seller if kind == "listing"
            else item.owner if kind == "vehicle"
            else item.dealer if kind in {"tractor", "equipment"}
            else item.lab.user if kind == "lab-test"
            else item.seller if kind == "order"
            else item
        )

    if kind == "area-admin-application":
        form = AreaAdminApplicationReviewForm(
            request.POST or None,
            initial={"areas": [], "permissions": [choice[0] for choice in AdminInvitationForm.permission_choices]},
        )
        requested_areas = item.requested_areas if isinstance(item.requested_areas, list) else []
        details = [
            (_("Applicant"), item_user.get_full_name() or item_user.email),
            (_("Email"), item_user.email),
            (_("Phone"), item_user.phone),
            (_("Requested areas"), ", ".join(
                f"{entry.get('district', '')} {entry.get('pincode', '')}".strip()
                for entry in requested_areas if isinstance(entry, dict)
            )),
            (_("Email verified"), item.email_verified),
        ]
    else:
        form = AdminReviewForm(
            request.POST or None,
            initial={"expected_status": item.account_status} if kind == "user" else None,
        )
        if kind == "user":
            action_choices = {
                User.AccountStatus.PENDING: [
                    ("approve", _("Approve")),
                    ("reject", _("Reject")),
                    ("suspend", _("Suspend")),
                ],
                User.AccountStatus.APPROVED: [("suspend", _("Suspend"))],
                User.AccountStatus.SUSPENDED: [("restore", _("Restore"))],
            }.get(item.account_status, [])
            if (
                item.account_status == User.AccountStatus.PENDING
                and _area_admin_assignments_for_user(item)
            ):
                action_choices = []
                if request.method == "POST":
                    raise PermissionDenied(
                        _("This account must be reviewed by its assigned Area Administrator.")
                    )
        elif kind == "order":
            form = None
            action_choices = []
        else:
            if kind == "document":
                is_pending = item.status == VerificationDocument.Status.PENDING
            elif kind == "vehicle":
                is_pending = item.status == Vehicle.Status.PENDING
            elif kind == "listing":
                is_pending = (
                    item.status == Listing.Status.PENDING or bool(item.pending_changes)
                )
            elif kind in {"tractor", "equipment", "lab-test"}:
                is_pending = item.status == Listing.Status.PENDING
            else:
                is_pending = not item.approved
            if is_pending:
                action_choices = [("approve", _("Approve")), ("reject", _("Reject"))]
            elif kind == "document" and item.status == VerificationDocument.Status.VERIFIED:
                action_choices = [("revoke", _("Revoke approval"))]
            else:
                action_choices = []
        if form is not None:
            form.fields["action"].choices = action_choices
        details = []
        if kind == "user":
            details = [
                (_("Name"), item.get_full_name()),
                (_("Email"), item.email),
                (_("Role"), item.get_role_display()),
                (_("Phone"), item.phone),
                (_("Address"), item.address),
                (_("Village"), item.village),
                (_("District / PIN code"), f"{item.district} {item.pincode}".strip()),
                (_("Account status"), item.get_account_status_display()),
                (_("Reason"), item.status_reason),
            ]
        elif kind == "document":
            details = [
                (_("Document owner"), item.user.email),
                (_("Document type"), item.get_kind_display()),
                (_("Brand"), item.brand_name),
                (_("Vehicle"), item.vehicle.registration_number if item.vehicle_id else ""),
                (_("Expires"), item.expires_on),
                (_("Submitted"), item.submitted_at),
            ]
        elif kind in {"listing", "tractor", "equipment"}:
            details = [
                (_("Owner"), item_user.email),
                (_("District"), item.district),
                (_("Status"), item.get_status_display()),
            ]
            for field_name in ("title", "brand", "model_name", "category", "description", "specifications",
                               "condition", "horsepower", "year", "price", "warranty_months",
                               "hours_run", "compatible_tractor_hp", "listing_type", "stock"):
                if hasattr(item, field_name):
                    details.append((_(field_name.replace("_", " ").title()), getattr(item, field_name)))
            if kind == "listing" and item.pending_changes:
                pending_listing_changes = [
                    (
                        _(field_name.replace("_", " ").title()),
                        getattr(item, field_name, ""),
                        value,
                    )
                    for field_name, value in item.pending_changes.items()
                    if field_name in {
                        "title", "description", "category", "price", "unit",
                        "district",
                    }
                ]
                pending_listing_media = item.pending_changes.get("media_assets", [])
                pending_listing_actor = item.pending_actor or item.seller
                pending_listing_reason = item.pending_reason
                pending_listing_submitted_at = item.pending_submitted_at
            if kind == "listing":
                current_listing_media = _listing_media_assets(item)
        elif kind == "vehicle":
            details = [
                (_("Owner"), item.owner.email),
                (_("Vehicle"), f"{item.vehicle_type} · {item.registration_number}"),
                (_("District"), item.district),
                (_("Insurance expiry"), item.insurance_expiry),
                (_("PUC expiry"), item.puc_expiry),
                (_("Documents valid"), item.documents_valid),
            ]
        elif kind in {"driver-profile", "lab-profile"}:
            details = [
                (_("Account"), item_user.email),
                (_("District / PIN code"), f"{item_user.district} {item_user.pincode}".strip()),
            ]
            field_names = (
                ("licence_number", "licence_type", "licence_expiry", "experience_years", "service_districts")
                if kind == "driver-profile"
                else ("lab_name", "registration_number", "address", "service_areas")
            )
            for field_name in field_names:
                details.append((_(field_name.replace("_", " ").title()), getattr(item, field_name)))
        elif kind == "lab-test":
            details = [
                (_("Laboratory"), item.lab.lab_name),
                (_("Owner"), item.lab.user.email),
                (_("Test"), item.name),
                (_("Category"), item.get_category_display()),
                (_("Description"), item.description),
                (_("Price"), item.price),
                (_("Turnaround days"), item.turnaround_days),
            ]
        elif kind == "order":
            details = [
                (_("Order"), f"#{item.pk} · {item.listing_title}"),
                (_("Buyer"), item.buyer.email),
                (_("Seller"), item.seller.email),
                (_("District"), item.listing_district),
                (_("Quantity"), item.quantity),
                (_("Total"), item.total),
                (_("Status"), item.get_status_display()),
                (_("Payment method"), item.get_payment_method_display()),
                (_("Created"), item.created_at),
            ]
        photos = getattr(item, "photos", [])
        if not isinstance(photos, list):
            photos = []
    review_history = AdminAuditLog.objects.filter(
        target_type=item.__class__.__name__,
        target_id=str(item.pk),
    ).select_related("actor")
    if kind != "listing":
        review_history = review_history[:25]
    decision_result = None
    if request.method == "POST" and form is not None and form.is_valid():
        action = form.cleaned_data["action"]
        reason = form.cleaned_data.get("reason", "").strip()
        try:
            with transaction.atomic():
                if kind == "area-admin-application":
                    application = AreaAdminApplication.objects.select_for_update().get(pk=item.pk)
                    applicant = UserModel.objects.select_for_update().get(pk=application.user_id)
                    if (
                        application.status != AreaAdminApplication.Status.PENDING
                        or not application.email_verified
                        or not applicant.email_verified
                        or applicant.pk == request.user.pk
                    ):
                        raise PermissionDenied
                    if action == "approve":
                        areas = list(form.cleaned_data["areas"])
                        changed = AreaAdminApplication.objects.filter(
                            pk=application.pk,
                            status=AreaAdminApplication.Status.PENDING,
                        ).update(
                            status=AreaAdminApplication.Status.APPROVED,
                            reviewed_by=request.user,
                            reviewed_at=timezone.now(),
                            review_reason="",
                        )
                        if changed != 1:
                            raise PermissionDenied
                        applicant.role = User.Role.AREA_ADMIN
                        applicant.account_status = User.AccountStatus.APPROVED
                        applicant.status_reason = ""
                        applicant.is_active = True
                        applicant.is_staff = False
                        applicant.is_superuser = False
                        applicant.save(update_fields=[
                            "role", "account_status", "status_reason", "is_active", "is_staff", "is_superuser"
                        ])
                        AreaAdminAssignment.objects.bulk_create([
                            AreaAdminAssignment(
                                administrator=applicant,
                                area=area,
                                permissions=form.cleaned_data["permissions"],
                            )
                            for area in areas
                        ])
                    elif action == "reject":
                        changed = AreaAdminApplication.objects.filter(
                            pk=application.pk,
                            status=AreaAdminApplication.Status.PENDING,
                        ).update(
                            status=AreaAdminApplication.Status.REJECTED,
                            reviewed_by=request.user,
                            reviewed_at=timezone.now(),
                            review_reason=reason,
                        )
                        if changed != 1:
                            raise PermissionDenied
                        applicant.account_status = User.AccountStatus.REJECTED
                        applicant.status_reason = reason
                        applicant.is_active = False
                        applicant.save(update_fields=["account_status", "status_reason", "is_active"])
                        invalidate_user_sessions(applicant)
                    else:
                        raise PermissionDenied
                    record_admin_action(
                        request.user,
                        f"area_admin_application_{action}d",
                        application,
                        f"{action.title()}d Area Administrator application for {applicant.email}",
                        request,
                        {"reason": reason, "areas": [str(area) for area in form.cleaned_data.get("areas", [])]},
                    )
                    notify(
                        applicant,
                        lambda: _(
                            "Your Area Administrator application was approved."
                        )
                        if action == "approve"
                        else _(
                            "Your Area Administrator application was rejected. "
                            "Reason: %(reason)s. Correct the details and apply again."
                        ) % {"reason": reason},
                        "/area-admin/" if action == "approve" else "/area-admin/apply/",
                        include_support_contact=action == "reject",
                    )
                elif kind == "user":
                    target = UserModel.objects.select_for_update().get(pk=item.pk)
                    if target.pk == request.user.pk or target.role in {User.Role.ADMIN, User.Role.AREA_ADMIN}:
                        raise PermissionDenied
                    previous_status = target.account_status
                    if form.cleaned_data["expected_status"] != previous_status:
                        raise PermissionDenied(
                            _("This account has already received a decision. Reload and review its current status.")
                        )
                    if previous_status not in {
                        User.AccountStatus.PENDING,
                        User.AccountStatus.REJECTED,
                        User.AccountStatus.SUSPENDED,
                    }:
                        raise PermissionDenied
                    if (
                        action in {"approve", "reject"}
                        and previous_status == User.AccountStatus.PENDING
                        and _area_admin_assignments_for_user(target)
                    ):
                        raise PermissionDenied(
                            _("This account must be reviewed by its assigned Area Administrator.")
                        )
                    if action in {"approve", "reject"} and previous_status != User.AccountStatus.PENDING:
                        raise PermissionDenied(_("Only a pending account can be approved or rejected."))
                    if action in {"approve", "restore"} and not target.email_verified:
                        raise PermissionDenied(_("Verify the user's email before approving the account."))
                    if action not in {"approve", "reject", "suspend", "restore"}:
                        raise PermissionDenied
                    status = {
                        "approve": User.AccountStatus.APPROVED,
                        "restore": User.AccountStatus.APPROVED,
                        "reject": User.AccountStatus.REJECTED,
                        "suspend": User.AccountStatus.SUSPENDED,
                    }[action]
                    if action == "suspend" and previous_status not in {
                        User.AccountStatus.PENDING,
                        User.AccountStatus.APPROVED,
                    }:
                        raise PermissionDenied
                    if action == "restore" and previous_status != User.AccountStatus.SUSPENDED:
                        raise PermissionDenied
                    changed = UserModel.objects.filter(
                        pk=target.pk,
                        account_status=previous_status,
                    ).update(
                        account_status=status,
                        status_reason="" if status == User.AccountStatus.APPROVED else reason,
                        is_active=status == User.AccountStatus.APPROVED,
                    )
                    if changed != 1:
                        raise PermissionDenied
                    target.refresh_from_db()
                    target.save(update_fields=["account_status", "status_reason", "is_active"])
                    if status in {User.AccountStatus.REJECTED, User.AccountStatus.SUSPENDED}:
                        invalidate_user_sessions(target)
                    record_admin_action(
                        request.user, f"user_{action}", target,
                        f"Super Admin {action}d user {target.email}", request, {"reason": reason},
                    )
                    notify(
                        target,
                        lambda: _(
                            "Your account was %(status)s by the Super Admin. %(reason)s"
                        ) % {
                            "status": target.get_account_status_display(),
                            "reason": target.status_reason,
                        },
                        "/login/",
                        include_support_contact=True,
                    )
                    if status == User.AccountStatus.APPROVED:
                        notify_professional_review(target)
                else:
                    decision_result = _decide_super_admin_asset(
                        request, kind, item, action, reason
                    )
        except PermissionDenied:
            raise
        if decision_result is False:
            messages.error(
                request,
                _("You cannot approve your own listing revision. The attempt was recorded."),
            )
            return redirect("super_admin_review", kind=kind, object_id=item.pk)
        messages.success(request, _("The review decision was saved."))
        return redirect("super_admin_dashboard")
    private_documents = item_user.verification_documents.order_by("-submitted_at") if item_user else []
    return render(
        request,
        "market/super_admin_review.html",
        {
            "item": item,
            "item_kind": kind,
            "item_user": item_user,
            "details": details,
            "photos": photos if kind != "area-admin-application" else [],
            "private_documents": private_documents,
            "review_history": review_history,
            "pending_listing_changes": pending_listing_changes,
            "pending_listing_media": pending_listing_media,
            "current_listing_media": current_listing_media,
            "pending_listing_actor": pending_listing_actor,
            "pending_listing_reason": pending_listing_reason,
            "pending_listing_submitted_at": pending_listing_submitted_at,
            "can_edit_listing": kind == "listing" and not bool(item.pending_changes),
            "profile_photo_url": getattr(item_user, "profile_photo_url", ""),
            "decision_available": bool(form and form.fields["action"].choices),
            "standard_decision_form": bool(form and form.fields["action"].choices)
            and (kind != "listing" or not bool(item.pending_changes)),
            "form": form,
        },
    )


def _decide_super_admin_asset(request, kind, item, action, reason):
    if action not in {"approve", "reject", "revoke"} or (
        action == "revoke" and kind != "document"
    ):
        raise PermissionDenied
    locked_item = item.__class__.objects.select_for_update().get(pk=item.pk)
    if kind == "document":
        owner = locked_item.user
        pending = locked_item.status == VerificationDocument.Status.PENDING
    elif kind == "listing":
        owner = locked_item.seller
        pending = (
            locked_item.status == Listing.Status.PENDING
            or bool(locked_item.pending_changes)
        )
    elif kind == "vehicle":
        owner = locked_item.owner
        pending = locked_item.status == Vehicle.Status.PENDING
    elif kind in {"tractor", "equipment"}:
        owner = locked_item.dealer
        pending = locked_item.status == Listing.Status.PENDING
    elif kind == "lab-test":
        owner = locked_item.lab.user
        pending = locked_item.status == Listing.Status.PENDING
    elif kind in {"driver-profile", "lab-profile"}:
        owner = locked_item.user
        pending = not locked_item.approved
    else:
        raise Http404
    revision_actor = locked_item.pending_actor if kind == "listing" else None
    if (
        kind == "listing"
        and action == "approve"
        and (
            owner.pk == request.user.pk
            or locked_item.pending_actor_id == request.user.pk
        )
    ):
        record_admin_action(
            request.user,
            "listing_revision_self_approval_blocked",
            locked_item,
            f"Super Admin approval blocked for own listing revision #{locked_item.pk}.",
            request,
            {
                "reason": locked_item.pending_reason,
                "requested_by": revision_actor.email if revision_actor else owner.email,
            },
        )
        return False
    can_revoke = (
        kind == "document"
        and action == "revoke"
        and locked_item.status == VerificationDocument.Status.VERIFIED
    )
    if owner.pk == request.user.pk or not pending and not can_revoke:
        raise PermissionDenied
    if action == "approve":
        if owner.account_status != User.AccountStatus.APPROVED:
            raise PermissionDenied(_("Approve the account before its documents or listings."))
        if kind in {"listing", "vehicle", "tractor", "equipment", "lab-test"} and not has_required_documents(owner):
            raise PermissionDenied(
                _("Approve all current required documents before approving this listing.")
            )
        if (
            kind == "document"
            and locked_item.kind == VerificationDocument.Kind.PHARMACY_LICENCE
            and owner.role == User.Role.PHARMA
            and (
                not (locked_item.expires_on or owner.licence_expiry)
                or (locked_item.expires_on or owner.licence_expiry) < timezone.localdate()
            )
        ):
            raise PermissionDenied(_("A current pharmacy licence is required."))
        if (
            kind == "document"
            and locked_item.expires_on
            and locked_item.expires_on < timezone.localdate()
        ):
            raise PermissionDenied(_("An expired document cannot be approved."))
        if (
            kind == "document"
            and locked_item.kind == VerificationDocument.Kind.DRIVING_LICENCE
            and owner.role == User.Role.DRIVER
        ):
            profile = DriverProfile.objects.select_for_update().filter(user=owner).first()
            if not profile or profile.licence_expiry < timezone.localdate():
                raise PermissionDenied(_("A current driving licence is required to approve this profile."))
        if (
            kind == "document"
            and locked_item.kind == VerificationDocument.Kind.DRIVING_LICENCE
            and owner.role == User.Role.DELIVERY
            and not (locked_item.expires_on or owner.licence_expiry)
        ):
            raise PermissionDenied(_("A current driving licence is required to approve this profile."))
        if kind == "vehicle" and not locked_item.documents_valid:
            raise PermissionDenied(_("Current insurance and PUC are required to approve a vehicle."))
        if kind in {"tractor", "equipment"} and not owner.dealer_verified:
            raise PermissionDenied(_("Verify the dealership documents before approving its listings."))
        if kind == "driver-profile" and not locked_item.licence_valid:
            raise PermissionDenied(_("A current driving licence is required to approve this profile."))
        if kind == "lab-test" and not locked_item.lab.approved:
            raise PermissionDenied(_("Approve the laboratory profile before its tests."))
    if kind == "document":
        document_status = (
            VerificationDocument.Status.VERIFIED
            if action == "approve"
            else VerificationDocument.Status.REJECTED
        )
        expected_document_status = (
            VerificationDocument.Status.VERIFIED
            if action == "revoke"
            else VerificationDocument.Status.PENDING
        )
        changed = VerificationDocument.objects.filter(
            pk=locked_item.pk,
            status=expected_document_status,
        ).update(
            status=document_status,
            reviewer=request.user,
            review_note="" if action == "approve" else reason,
            reviewed_at=timezone.now(),
        )
        if changed != 1:
            raise PermissionDenied
        if locked_item.kind == VerificationDocument.Kind.PHARMACY_LICENCE and owner.role == User.Role.PHARMA:
            owner.licence_verified = action == "approve"
            owner.save(update_fields=["licence_verified"])
        elif locked_item.kind == VerificationDocument.Kind.DRIVING_LICENCE and owner.role == User.Role.DRIVER:
            profile = DriverProfile.objects.select_for_update().filter(user=owner).first()
            if profile:
                profile.approved = action == "approve"
                profile.review_reason = "" if action == "approve" else reason
                profile.save(update_fields=["approved", "review_reason"])
        elif locked_item.kind == VerificationDocument.Kind.ACCREDITATION and owner.role == User.Role.LAB_OWNER:
            profile = LabProfile.objects.select_for_update().filter(user=owner).first()
            if profile:
                profile.approved = action == "approve"
                profile.review_reason = "" if action == "approve" else reason
                profile.save(update_fields=["approved", "review_reason"])
    elif kind == "listing":
        if not locked_item.pending_changes and locked_item.status != Listing.Status.PENDING:
            raise PermissionDenied
        is_revision = bool(locked_item.pending_changes)
        old_values = _listing_revision_values(locked_item)
        revision_reason = locked_item.pending_reason
        proposed_values = {
            field_name: value
            for field_name, value in locked_item.pending_changes.items()
            if field_name in {
                "title", "description", "category", "price", "unit", "district",
                "media_assets",
            }
        }
        if action == "approve":
            changes = locked_item.pending_changes
            allowed_fields = {
                "title", "description", "category", "price", "unit",
                "district", "image_url", "media_type", "media_assets",
            }
            for field_name, value in changes.items():
                if field_name in allowed_fields:
                    setattr(locked_item, field_name, value)
            next_media = changes.get(
                "media_assets", old_values["media_assets"]) if is_revision else old_values["media_assets"]
            _set_listing_primary_media(locked_item, next_media)
            if locked_item.status in {Listing.Status.PENDING, Listing.Status.REJECTED}:
                locked_item.status = Listing.Status.APPROVED
                locked_item.active = True
                locked_item.verified = True
            locked_item.pending_changes = {}
            locked_item.pending_reason = ""
            locked_item.pending_actor = None
            locked_item.pending_submitted_at = None
            locked_item.review_reason = ""
            if is_revision:
                _schedule_listing_media_cleanup(
                    [asset for asset in old_values["media_assets"] if asset.get("public_id") not in {
                        item.get("public_id") for item in next_media
                    }]
                )
            new_values = _listing_revision_values(locked_item)
        else:
            rejected_media = (
                locked_item.pending_changes.get("media_assets", [])
                if is_revision
                else old_values["media_assets"]
            )
            locked_item.pending_changes = {}
            locked_item.pending_reason = ""
            locked_item.pending_actor = None
            locked_item.pending_submitted_at = None
            if not is_revision and locked_item.status == Listing.Status.PENDING:
                locked_item.status = Listing.Status.REJECTED
                locked_item.active = False
                locked_item.verified = False
                locked_item.media_assets = []
                locked_item.image_url = ""
                locked_item.media_type = Listing.MediaType.IMAGE
            _schedule_listing_media_cleanup(
                [asset for asset in rejected_media if asset.get("public_id") not in {
                    item.get("public_id") for item in old_values["media_assets"]
                }]
                if is_revision
                else rejected_media
            )
            locked_item.review_reason = reason
            new_values = _listing_revision_values(locked_item)
        decision = "approved" if action == "approve" else "rejected"
        locked_item.save(update_fields=[
            "title", "description", "category", "price",
            "unit", "district", "image_url", "media_type", "media_assets", "pending_changes",
            "status", "active", "verified", "review_reason", "pending_reason",
            "pending_actor", "pending_submitted_at",
        ])
        _record_listing_history(
            request,
            request.user,
            locked_item,
            f"listing_{'revision_' if is_revision else ''}{decision}",
            f"Super Admin {decision} listing #{locked_item.pk}.",
            reason=reason,
            old_values=old_values,
            new_values=new_values,
            extra_details={
                "revision_reason": revision_reason,
                "requested_by": revision_actor.email if revision_actor else owner.email,
                "proposed_values": proposed_values,
            },
        )
    elif kind in {"vehicle", "tractor", "equipment"}:
        approved_status = Vehicle.Status.APPROVED if kind == "vehicle" else Listing.Status.APPROVED
        rejected_status = Vehicle.Status.REJECTED if kind == "vehicle" else Listing.Status.REJECTED
        changed = locked_item.__class__.objects.filter(
            pk=locked_item.pk,
            status=Vehicle.Status.PENDING if kind == "vehicle" else Listing.Status.PENDING,
        ).update(
            status=approved_status if action == "approve" else rejected_status,
            active=action == "approve",
            review_reason="" if action == "approve" else reason,
        )
        if changed != 1:
            raise PermissionDenied
    elif kind == "lab-test":
        changed = LabTest.objects.filter(pk=locked_item.pk, status=Listing.Status.PENDING).update(
            status=Listing.Status.APPROVED if action == "approve" else Listing.Status.REJECTED,
            active=action == "approve",
            review_reason="" if action == "approve" else reason,
        )
        if changed != 1:
            raise PermissionDenied
    else:
        changed = locked_item.__class__.objects.filter(pk=locked_item.pk, approved=False).update(
            approved=action == "approve",
            review_reason="" if action == "approve" else reason,
        )
        if changed != 1:
            raise PermissionDenied
    if kind != "listing":
        record_admin_action(
            request.user,
            f"{kind.replace('-', '_')}_{action}",
            locked_item,
            f"Super Admin {action}d {kind} #{locked_item.pk}",
            request,
            {"reason": reason},
        )

    def notification():
        if (
            kind == "listing"
            and is_revision
            and revision_actor
            and revision_actor.role == User.Role.AREA_ADMIN
        ):
            if action == "approve":
                return _(
                    "The Area Administrator's changes to your listing were approved. "
                    "Edit reason: %(reason)s"
                ) % {"reason": revision_reason}
            return _(
                "The Area Administrator's listing changes were rejected. "
                "Edit reason: %(edit_reason)s. Decision reason: %(decision_reason)s"
            ) % {"edit_reason": revision_reason, "decision_reason": reason}
        if action == "approve":
            return _("Your submitted item was approved.")
        if action == "revoke":
            return _("Your approved document was revoked. Reason: %(reason)s.") % {
                "reason": reason
            }
        return _(
            "Your submitted item was rejected. Reason: %(reason)s. "
            "Update it and submit it for review again."
        ) % {"reason": reason}

    notify(
        owner,
        notification,
        reverse("account_documents")
        if kind == "document"
        else reverse("my_listings")
        if kind == "listing"
        else reverse("account_profile"),
    )


@login_required
@require_POST
def super_admin_invite(request):
    require_super_admin(request.user)
    form = AdminInvitationForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Enter a new email and select at least one service area."))
        return redirect("super_admin_dashboard")
    token = secrets.token_urlsafe(40)
    invite = AdminInvitation.objects.create(
        email=form.cleaned_data["email"],
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        invited_by=request.user,
        expires_at=timezone.now() + timedelta(days=2),
        permissions=form.cleaned_data["permissions"],
    )
    invite.areas.set(form.cleaned_data["areas"])
    invite_url = f"{settings.SITE_URL}{reverse('area_admin_invite_accept', kwargs={'token': token})}"
    try:
        from django.core.mail import send_mail

        send_mail(
            "InnovateFarmEasy360 area administrator invitation",
            f"Set your password and accept the invitation within 48 hours: {invite_url}",
            settings.DEFAULT_FROM_EMAIL,
            [invite.email],
            fail_silently=False,
        )
    except (OSError, SMTPException):
        invite.delete()
        logger.exception("Could not send Area Administrator invitation")
        messages.error(request, _("Invitation email could not be sent. Check SMTP settings and try again."))
    else:
        record_admin_action(request.user, "area_admin_invited", invite,
                            f"Invited {invite.email} as area administrator", request)
        messages.success(
            request,
            _("Invitation sent to %(email)s.") % {"email": invite.email},
        )
    return redirect("super_admin_dashboard")


def area_admin_invite_accept(request, token):
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    invite = get_object_or_404(
        AdminInvitation.objects.prefetch_related("areas"),
        token_hash=token_hash,
        accepted_at__isnull=True,
        expires_at__gt=timezone.now(),
    )
    form = PasswordSetForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        try:
            with transaction.atomic():
                invite = AdminInvitation.objects.select_for_update().prefetch_related("areas").get(
                    pk=invite.pk,
                    accepted_at__isnull=True,
                    expires_at__gt=timezone.now(),
                )
                if UserModel.objects.filter(email__iexact=invite.email).exists():
                    messages.error(request, _("An account already uses this email. Contact the Super Admin."))
                else:
                    administrator = UserModel(
                        email=invite.email,
                        role=User.Role.AREA_ADMIN,
                        is_active=True,
                        email_verified=True,
                        is_staff=False,
                        is_superuser=False,
                    )
                    administrator.set_password(form.cleaned_data["password"])
                    administrator.save()
                    AreaAdminAssignment.objects.bulk_create(
                        [
                            AreaAdminAssignment(
                                administrator=administrator,
                                area=area,
                                permissions=invite.permissions,
                            )
                            for area in invite.areas.all()
                        ]
                    )
                    invite.accepted_at = timezone.now()
                    invite.save(update_fields=["accepted_at"])
                    record_admin_action(
                        invite.invited_by,
                        "area_admin_created",
                        administrator,
                        f"Area administrator {administrator.email} accepted an invitation",
                    )
                    for assignment in administrator.area_assignments.select_related("area"):
                        record_admin_action(
                            invite.invited_by,
                            "area_admin_assigned",
                            assignment,
                            f"Assigned {administrator.email} to {assignment.area}",
                        )
        except AdminInvitation.DoesNotExist:
            raise Http404("This invitation has expired or was already accepted.")
        except IntegrityError:
            messages.error(request, _("This invitation could not be accepted. Contact the Super Admin."))
        else:
            if invite.accepted_at:
                messages.success(request, _("Invitation accepted. Sign in to your area administrator dashboard."))
                return redirect("login")
    return render(request, "market/area_admin_invite.html", {"form": form, "email": invite.email})


@login_required
@require_POST
def super_admin_area_save(request):
    require_super_admin(request.user)
    form = AreaScopeForm(request.POST)
    if form.is_valid():
        area = form.save()
        record_admin_action(request.user, "service_area_created", area, f"Created service area {area}", request)
        messages.success(request, _("Service area added."))
    else:
        messages.error(request, _("Enter a district or pincode for this area."))
    return redirect("super_admin_dashboard")


@login_required
@require_POST
def super_admin_admin_update(request):
    require_super_admin(request.user)
    form = AdminReassignmentForm(request.POST)
    if form.is_valid():
        administrator = form.cleaned_data["administrator"]
        if administrator.is_superuser or administrator.role != User.Role.AREA_ADMIN:
            raise PermissionDenied
        old_areas = list(administrator.area_assignments.select_related(
            "area").values_list("area__district", "area__pincode"))
        old_permissions = list(
            administrator.area_assignments.values_list("permissions", flat=True)
        )
        active = form.cleaned_data["active"]
        reason = form.cleaned_data["reason"].strip()
        if not active and administrator.is_active and not reason:
            messages.error(request, _("A reason is required to suspend an Area Administrator."))
            return redirect("super_admin_dashboard")
        if active and not administrator.email_verified:
            raise PermissionDenied
        with transaction.atomic():
            AreaAdminAssignment.objects.filter(administrator=administrator).delete()
            assignments = [
                AreaAdminAssignment(
                    administrator=administrator,
                    area=area,
                    permissions=form.cleaned_data["permissions"],
                )
                for area in form.cleaned_data["areas"]
            ]
            AreaAdminAssignment.objects.bulk_create(assignments)
            administrator.is_active = active
            administrator.account_status = (
                User.AccountStatus.APPROVED if active else User.AccountStatus.SUSPENDED
            )
            administrator.status_reason = "" if active else reason
            administrator.save(update_fields=["is_active", "account_status", "status_reason"])
        if not active:
            invalidate_user_sessions(administrator)
        record_admin_action(
            request.user,
            "area_admin_reassigned",
            administrator,
            f"Updated area access for {administrator.email}",
            request,
            {
                "previous_areas": old_areas,
                "new_areas": [str(area) for area in form.cleaned_data["areas"]],
                "previous_permissions": old_permissions,
                "new_permissions": form.cleaned_data["permissions"],
                "active": administrator.is_active,
                "reason": reason if not active else "",
            },
        )
        notify(
            administrator,
            lambda: _("Your Area Administrator access was %(status)s. %(reason)s") % {
                "status": administrator.get_account_status_display(),
                "reason": administrator.status_reason,
            },
            "/login/",
            include_support_contact=True,
        )
        messages.success(
            request,
            _("Area administrator %(email)s updated.") % {"email": administrator.email},
        )
    else:
        messages.error(request, _("Choose an area administrator and valid area assignments."))
    return redirect("super_admin_dashboard")


@login_required
def account_profile(request):
    form = ProfileForm(request.POST if request.method == "POST" else None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        photo_url = form.cleaned_data["profile_photo_url"]
        if photo_url and photo_url != request.user.profile_photo_url:
            try:
                validate_profile_photo_url(
                    photo_url,
                    f"innovatefarm/{request.user.pk}/profile-photo",
                )
            except (ServiceError, ValidationError) as error:
                form.add_error("profile_photo_url", str(error))
        if form.is_valid():
            form.save()
            messages.success(request, _("Your profile has been updated."))
            return apply_preferred_language(redirect("account_profile"), request.user)
    return render(
        request,
        "market/account/profile.html",
        {
            "form": form,
            "cloudinary_configured": bool(
                settings.CLOUDINARY_URL
            ),
            "profile_signature_url": reverse("profile_photo_upload_signature"),
            "generic_signature_url": reverse("cloudinary_signature"),
        },
    )


def legacy_account_page(request, destination):
    return redirect(destination, permanent=True)


def _account_document_row(
    label,
    document=None,
    expires_on=None,
    fallback_status="",
    fallback_reason="",
    download_url="",
    optional=False,
    brand_name="",
    vehicle=None,
):
    effective_expiry = (
        document.expires_on if document and document.expires_on else expires_on
    )
    if effective_expiry and effective_expiry < timezone.localdate():
        status = "expired"
    elif document:
        status = {
            VerificationDocument.Status.PENDING: "pending",
            VerificationDocument.Status.VERIFIED: "approved",
            VerificationDocument.Status.REJECTED: "rejected",
        }.get(document.status, "missing")
        fallback_reason = document.review_note
        download_url = reverse("verification_document_download", args=[document.pk])
        brand_name = document.brand_name or brand_name
    elif fallback_status:
        status = fallback_status
    else:
        status = "missing"
    return {
        "label": label,
        "status": status,
        "reason": fallback_reason,
        "expires_on": effective_expiry,
        "download_url": download_url,
        "optional": optional,
        "brand_name": brand_name,
        "vehicle": vehicle,
    }


def _account_documents_for_user(user):
    role = user.role
    rows = []
    documents = user.verification_documents.order_by("-submitted_at")

    def latest(kind, *, brand_name="", vehicle=None):
        query = documents.filter(kind=kind, brand_name__iexact=brand_name)
        if vehicle:
            query = query.filter(vehicle=vehicle)
        else:
            query = query.filter(vehicle__isnull=True)
        return query.first()

    if role == User.Role.FARMER:
        rows.append(_account_document_row(
            _("Land record (7/12 extract)"),
            latest(VerificationDocument.Kind.LAND_RECORD),
            optional=True,
        ))
    elif role == User.Role.COMPANY:
        for kind in ROLE_DOCUMENT_KINDS[role]:
            rows.append(_account_document_row(
                dict(VerificationDocument.Kind.choices)[kind],
                latest(kind),
            ))
    elif role == User.Role.SHOPKEEPER:
        rows.append(_account_document_row(
            _("Shop licence"),
            latest(VerificationDocument.Kind.SHOP_LICENCE),
        ))
        if user.gstin:
            rows.append(_account_document_row(
                _("GSTIN certificate"),
                latest(VerificationDocument.Kind.GST_CERTIFICATE),
            ))
    elif role == User.Role.PHARMA:
        document = latest(VerificationDocument.Kind.PHARMACY_LICENCE)
        rows.append(_account_document_row(
            _("Drug or pesticide sale licence"),
            document,
            expires_on=user.licence_expiry,
            fallback_status="approved" if user.licence_verified else "",
        ))
    elif role == User.Role.VEHICLE:
        for kind, label in (
            (VerificationDocument.Kind.VEHICLE_RC, _("Account vehicle registration")),
            (VerificationDocument.Kind.VEHICLE_INSURANCE, _("Account vehicle insurance")),
            (VerificationDocument.Kind.VEHICLE_PUC, _("Account vehicle PUC")),
        ):
            rows.append(_account_document_row(label, latest(kind)))
        for vehicle in Vehicle.objects.filter(owner=user).order_by("registration_number"):
            fallback_status = {
                Vehicle.Status.PENDING: "pending",
                Vehicle.Status.APPROVED: "approved",
                Vehicle.Status.REJECTED: "rejected",
            }.get(vehicle.status, "")
            fallback_reason = vehicle.review_reason
            for kind, label, legacy_id, expiry in (
                (VerificationDocument.Kind.VEHICLE_RC, _("RC"), vehicle.rc_document_id, None),
                (
                    VerificationDocument.Kind.VEHICLE_INSURANCE,
                    _("Insurance"),
                    vehicle.insurance_document_id,
                    vehicle.insurance_expiry,
                ),
                (VerificationDocument.Kind.VEHICLE_PUC, _("PUC"), "", vehicle.puc_expiry),
            ):
                document = latest(kind, vehicle=vehicle)
                legacy_url = (
                    reverse(
                        "vehicle_document_download",
                        kwargs={"vehicle_id": vehicle.pk, "kind": kind},
                    )
                    if legacy_id and not document
                    else ""
                )
                rows.append(_account_document_row(
                    f"{vehicle.registration_number} · {label}",
                    document,
                    expires_on=expiry,
                    fallback_status=fallback_status if legacy_id or kind == VerificationDocument.Kind.VEHICLE_PUC and expiry else "",
                    fallback_reason=fallback_reason,
                    download_url=legacy_url,
                    vehicle=vehicle,
                ))
    elif role == User.Role.DRIVER:
        profile = DriverProfile.objects.filter(user=user).first()
        document = latest(VerificationDocument.Kind.DRIVING_LICENCE)
        rows.append(_account_document_row(
            _("Driving licence"),
            document,
            expires_on=profile.licence_expiry if profile else user.licence_expiry,
            fallback_status=(
                "approved" if profile and profile.approved
                else "pending" if profile
                else ""
            ),
            fallback_reason=profile.review_reason if profile else "",
            download_url=(
                reverse("driver_licence_download", args=[profile.pk])
                if profile and not document
                else ""
            ),
        ))
    elif role == User.Role.DELIVERY:
        rows.append(_account_document_row(
            _("Driving licence"),
            latest(VerificationDocument.Kind.DRIVING_LICENCE),
            expires_on=user.licence_expiry,
        ))
        if user.delivery_vehicle_type or user.delivery_vehicle_number:
            for kind, label in (
                (VerificationDocument.Kind.VEHICLE_RC, _("Vehicle RC")),
                (VerificationDocument.Kind.VEHICLE_INSURANCE, _("Vehicle insurance")),
            ):
                rows.append(_account_document_row(label, latest(kind)))
    elif role == User.Role.LAB_OWNER:
        profile = LabProfile.objects.filter(user=user).first()
        document = latest(VerificationDocument.Kind.ACCREDITATION)
        rows.append(_account_document_row(
            _("Accreditation or registration certificate"),
            document,
            fallback_status=(
                "approved" if profile and profile.approved
                else "pending" if profile
                else ""
            ),
            fallback_reason=profile.review_reason if profile else "",
            download_url=(
                reverse("lab_registration_document_download", args=[profile.pk])
                if profile and not document
                else ""
            ),
        ))
    elif role == User.Role.TRACTOR_DEALER:
        for brand in (item.strip() for item in user.dealer_brands.split(",") if item.strip()):
            rows.append(_account_document_row(
                _("Dealership authorisation"),
                latest(VerificationDocument.Kind.DEALER_BRAND_AUTH, brand_name=brand),
                brand_name=brand,
            ))
        if user.gstin:
            rows.append(_account_document_row(
                _("GSTIN certificate"),
                latest(VerificationDocument.Kind.GST_CERTIFICATE),
            ))
    elif role == User.Role.EQUIPMENT_DEALER:
        rows.append(_account_document_row(
            _("Business registration"),
            latest(VerificationDocument.Kind.BUSINESS_REGISTRATION)
            or latest(VerificationDocument.Kind.BUSINESS),
        ))
        if user.gstin:
            rows.append(_account_document_row(
                _("GSTIN certificate"),
                latest(VerificationDocument.Kind.GST_CERTIFICATE),
            ))
    return rows


def _render_account_documents(request, form=None):
    vehicles = (
        list(Vehicle.objects.filter(owner=request.user).order_by("registration_number"))
        if request.user.role == User.Role.VEHICLE
        else []
    )
    return render(
        request,
        "market/account/documents.html",
        {
            "document_rows": _account_documents_for_user(request.user),
            "document_gate": document_gate_for(request.user),
            "document_form": form or VerificationDocumentForm(user=request.user),
            "has_document_types": bool(ROLE_DOCUMENT_KINDS.get(request.user.role)),
            "cloudinary_configured": bool(
                settings.CLOUDINARY_URL
            ),
            "vehicles": vehicles,
            "has_vehicles": bool(vehicles),
        },
    )


@login_required
def account_documents(request):
    if request.user.role not in ROLE_DOCUMENT_KINDS:
        raise PermissionDenied
    return _render_account_documents(request)


@login_required
@require_http_methods(["GET", "POST"])
def account_payout(request):
    if (
        request.user.role not in EARNING_ROLES
        or request.user.account_status != User.AccountStatus.APPROVED
    ):
        raise PermissionDenied
    form = PayoutDetailsForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        if not request.user.check_password(form.cleaned_data["current_password"]):
            form.add_error("current_password", _("Your current password is incorrect."))
        else:
            save_encrypted_payout_details(request.user, form.cleaned_data)
            notify(
                request.user,
                lambda: _("Your encrypted payout details were changed."),
                reverse("account_payout"),
            )
            messages.success(request, _("Your payout details were securely saved."))
            return redirect("account_payout")
    return render(
        request,
        "market/account/payout.html",
        {
            "form": form,
            "payout_details": getattr(request.user, "payout_details", None),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def account_payments(request):
    user = request.user
    purchases = (
        Order.objects.filter(buyer=user)
        .select_related("listing", "seller")
        .prefetch_related("payments")
    )
    order_payments = Payment.objects.filter(order__buyer=user).select_related("order", "order__listing")
    lab_payments = LabPayment.objects.filter(
        booking__farmer=user
    ).select_related("booking", "booking__test")
    ledger_entries = user.ledger_entries.select_related("order", "bulk_order")[:100]
    return render(
        request,
        "market/account/payments.html",
        {
            "purchases": purchases,
            "order_payments": order_payments,
            "lab_payments": lab_payments,
            "refunds": order_payments.filter(refund__isnull=False).select_related("refund"),
            "lab_refunds": lab_payments.filter(status=Payment.Status.REFUNDED),
            "ledger_entries": ledger_entries,
            "delivery_earnings": DeliveryTask.objects.filter(
                partner=user,
                status=DeliveryTask.Status.DELIVERED,
            ).select_related("order", "order__listing"),
            "driver_earnings": DriverTrip.objects.filter(
                driver__user=user,
                status=DriverTrip.Status.COMPLETED,
            ).select_related("requester"),
            "vehicle_earnings": VehicleBooking.objects.filter(
                vehicle__owner=user,
                status=VehicleBooking.Status.COMPLETED,
            ).select_related("vehicle", "requester"),
            "lab_earnings": LabBooking.objects.filter(
                lab__user=user,
                payment_status=Payment.Status.PAID,
            ).select_related("test", "farmer"),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def account_security(request):
    form = TranslatablePasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, _("Your password has been changed."))
        return redirect("account_security")
    return render(request, "market/account/security.html", {"form": form})


def _profile_owner_for_request(request):
    if request.user.is_authenticated:
        return (
            request.user
            if request.user.account_status == User.AccountStatus.APPROVED
            else None
        )
    applicant_id = request.session.get("account_review_user_id")
    if not applicant_id:
        return None
    applicant = UserModel.objects.filter(
        pk=applicant_id,
        account_status__in=[User.AccountStatus.PENDING, User.AccountStatus.REJECTED],
    ).first()
    if (
        applicant
        and applicant.account_status == User.AccountStatus.REJECTED
        and request.session.get("account_review_otp_user_id") != applicant.pk
    ):
        return None
    return applicant


@login_required
@require_POST
def payout_details_save(request):
    return account_payout(request)


@require_POST
def document_upload_signature(request):
    owner = _profile_owner_for_request(request)
    if not owner or not ROLE_DOCUMENT_KINDS.get(owner.role):
        raise PermissionDenied
    try:
        signature = create_document_upload_signature(owner)
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)
    return JsonResponse(signature)


@require_POST
def profile_photo_upload_signature(request):
    owner = _profile_owner_for_request(request)
    if not owner:
        raise PermissionDenied
    try:
        signature = create_profile_photo_signature(owner)
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)
    return JsonResponse(signature)


@require_POST
def document_submit(request):
    owner = _profile_owner_for_request(request)
    if not owner:
        raise PermissionDenied
    return_to_status = not request.user.is_authenticated
    form = VerificationDocumentForm(request.POST, user=owner)
    if not form.is_valid():
        messages.error(request, _("Upload a supported document before submitting it for review."))
        if return_to_status:
            return redirect("account_status")
        return _render_account_documents(request, form)
    try:
        with transaction.atomic():
            document = validate_verification_asset(
                owner,
                form.cleaned_data["kind"],
                form.cleaned_data["public_id"],
                form.cleaned_data["resource_type"],
                form.cleaned_data["file_format"],
                form.cleaned_data.get("brand_name", ""),
            )
            document.expires_on = form.cleaned_data.get("expires_on")
            document.vehicle = form.cleaned_data.get("vehicle")
            document.save(update_fields=["expires_on", "vehicle"])
            if document.kind == VerificationDocument.Kind.PHARMACY_LICENCE:
                owner.licence_expiry = document.expires_on
                owner.licence_verified = False
                owner.save(update_fields=["licence_expiry", "licence_verified"])
            elif document.kind == VerificationDocument.Kind.DRIVING_LICENCE:
                owner.licence_expiry = document.expires_on
                owner.save(update_fields=["licence_expiry"])
                driver_profile = DriverProfile.objects.filter(user=owner).first()
                if driver_profile:
                    driver_profile.licence_document_id = document.public_id
                    driver_profile.licence_document_format = document.file_format
                    driver_profile.licence_expiry = document.expires_on
                    driver_profile.approved = False
                    driver_profile.review_reason = ""
                    driver_profile.save(update_fields=[
                        "licence_document_id",
                        "licence_document_format",
                        "licence_expiry",
                        "approved",
                        "review_reason",
                    ])
            elif document.kind == VerificationDocument.Kind.ACCREDITATION:
                lab_profile = LabProfile.objects.filter(user=owner).first()
                if lab_profile:
                    lab_profile.registration_document_id = document.public_id
                    lab_profile.registration_document_format = document.file_format
                    lab_profile.approved = False
                    lab_profile.review_reason = ""
                    lab_profile.save(update_fields=[
                        "registration_document_id",
                        "registration_document_format",
                        "approved",
                        "review_reason",
                    ])
            elif document.vehicle_id:
                vehicle = document.vehicle
                if document.kind == VerificationDocument.Kind.VEHICLE_RC:
                    vehicle.rc_document_id = document.public_id
                elif document.kind == VerificationDocument.Kind.VEHICLE_INSURANCE:
                    vehicle.insurance_document_id = document.public_id
                    vehicle.insurance_expiry = document.expires_on
                elif document.kind == VerificationDocument.Kind.VEHICLE_PUC:
                    vehicle.puc_expiry = document.expires_on
                vehicle.status = Vehicle.Status.PENDING
                vehicle.active = False
                vehicle.review_reason = ""
                vehicle.save(update_fields=[
                    "rc_document_id",
                    "insurance_document_id",
                    "insurance_expiry",
                    "puc_expiry",
                    "status",
                    "active",
                    "review_reason",
                ])
    except IntegrityError:
        messages.error(request, _("This document has already been submitted."))
    except (ServiceError, ValidationError) as error:
        messages.error(request, str(error))
    else:
        notify_super_admins(
            lambda: _("A verification document is waiting for Super Admin review.")
        )
        notify(
            owner,
            lambda: _("Your verification document was submitted for Super Admin review."),
            reverse("login")
            if return_to_status
            else reverse("account_documents"),
        )
        messages.success(
            request,
            _("%(document)s submitted for administrator review.")
            % {"document": document.get_kind_display()},
        )
    return redirect("account_status" if return_to_status else "account_documents")


@require_GET
def verification_document_download(request, document_id):
    document = get_object_or_404(VerificationDocument, pk=document_id)
    owner = _profile_owner_for_request(request)
    permitted = (
        (owner and document.user_id == owner.pk)
        or (
            request.user.is_authenticated
            and is_super_admin(request.user)
        )
        or (
            request.user.is_authenticated
            and
            request.user.role == User.Role.AREA_ADMIN
            and object_matches_area(request.user, document.user.district, document.user.pincode)
        )
    )
    if not permitted:
        raise PermissionDenied
    return _private_cloudinary_download(
        document.public_id,
        document.file_format,
        document.resource_type,
    )


@login_required
@require_GET
def vehicle_document_download(request, vehicle_id, kind):
    vehicle = get_object_or_404(
        Vehicle.objects.select_related("owner"),
        pk=vehicle_id,
    )
    permitted = (
        vehicle.owner_id == request.user.pk
        or is_super_admin(request.user)
        or (
            request.user.role == User.Role.AREA_ADMIN
            and object_matches_area(request.user, vehicle.district, vehicle.owner.pincode)
        )
    )
    if not permitted:
        raise PermissionDenied
    document_id = {
        VerificationDocument.Kind.VEHICLE_RC: vehicle.rc_document_id,
        VerificationDocument.Kind.VEHICLE_INSURANCE: vehicle.insurance_document_id,
    }.get(kind)
    if not document_id:
        raise Http404
    file_format = document_id.rsplit(".", 1)[-1].lower()
    if file_format not in {"pdf", "jpg", "jpeg", "png", "webp"}:
        raise Http404
    resource_type = "raw" if file_format == "pdf" else "image"
    return _private_cloudinary_download(document_id, file_format, resource_type)


@role_required(User.Role.TRACTOR_DEALER)
@require_http_methods(["GET", "POST"])
def tractor_listing_create(request):
    blocked = require_listing_documents(request)
    if blocked:
        return blocked
    form = TractorListingForm(request.POST or None, dealer=request.user)
    if request.method == "POST" and form.is_valid():
        if form.cleaned_data["condition"] == TractorListing.Condition.USED:
            try:
                for id_field, format_field in (
                    ("rc_document_id", "rc_document_format"),
                    ("insurance_document_id", "insurance_document_format"),
                ):
                    asset = validate_private_upload(
                        form.cleaned_data[id_field],
                        f"innovatefarm/verification/{request.user.pk}",
                        form.cleaned_data[format_field],
                        {"pdf", "jpg", "jpeg", "png", "webp"},
                    )
                    resource_field = id_field.replace("_document_id", "_document_resource_type")
                    if (
                        form.cleaned_data[resource_field] not in {"raw", "image"}
                        or form.cleaned_data[resource_field] != asset.get("resource_type")
                    ):
                        raise ValidationError(_("Choose a supported private document type."))
            except (ServiceError, ValidationError) as error:
                form.add_error(None, str(error))
            else:
                listing = form.save(commit=False)
                listing.dealer = request.user
                listing.status = Listing.Status.PENDING
                listing.active = False
                listing.save()
                notify_super_admins(
                    lambda: _("A tractor listing is waiting for Super Admin review.")
                )
                notify(
                    request.user,
                    lambda: _("Your tractor listing was submitted for Super Admin review."),
                    "/dashboard/",
                )
                messages.success(request, _("Tractor listing submitted for Super Admin review."))
                return redirect("dashboard")
        else:
            listing = form.save(commit=False)
            listing.dealer = request.user
            listing.status = Listing.Status.PENDING
            listing.active = False
            listing.save()
            notify_super_admins(
                lambda: _("A tractor listing is waiting for Super Admin review.")
            )
            notify(
                request.user,
                lambda: _("Your tractor listing was submitted for Super Admin review."),
                "/dashboard/",
            )
            messages.success(request, _("Tractor listing submitted for Super Admin review."))
            return redirect("dashboard")
    return render(request, "market/dealer_listing_form.html", {
        "form": form,
        "title": _("List a tractor"),
        "kind": "tractor",
        "allow_video": True,
        "generic_signature_url": reverse("cloudinary_signature"),
    })


@role_required(User.Role.EQUIPMENT_DEALER)
@require_http_methods(["GET", "POST"])
def equipment_listing_create(request):
    blocked = require_listing_documents(request)
    if blocked:
        return blocked
    form = EquipmentListingForm(request.POST or None, dealer=request.user)
    if request.method == "POST" and form.is_valid():
        listing = form.save(commit=False)
        listing.dealer = request.user
        listing.status = Listing.Status.PENDING
        listing.active = False
        listing.save()
        notify_super_admins(
            lambda: _("An equipment listing is waiting for Super Admin review.")
        )
        notify(
            request.user,
            lambda: _("Your equipment listing was submitted for Super Admin review."),
            "/dashboard/",
        )
        messages.success(request, _("Equipment listing submitted for Super Admin review."))
        return redirect("dashboard")
    return render(request, "market/dealer_listing_form.html", {
        "form": form,
        "title": _("List farm equipment"),
        "kind": "equipment",
        "allow_video": False,
        "generic_signature_url": reverse("cloudinary_signature"),
    })


def _dealer_price_filter(queryset, request):
    for query_key, lookup, label in (
        ("min_price", "price__gte", _("minimum")),
        ("max_price", "price__lte", _("maximum")),
    ):
        raw_price = request.GET.get(query_key, "").strip()
        if not raw_price:
            continue
        try:
            price = Decimal(raw_price)
        except (InvalidOperation, ValueError):
            messages.error(
                request,
                _("Enter a valid %(label)s price.") % {"label": label},
            )
            continue
        if not price.is_finite() or price < 0:
            messages.error(
                request,
                _("Enter a valid %(label)s price.") % {"label": label},
            )
            continue
        queryset = queryset.filter(**{lookup: price})
    return queryset


def tractor_board(request):
    TractorEnquiry.objects.filter(
        status=TractorEnquiry.Status.REQUESTED,
        expires_at__lte=timezone.now(),
    ).update(status=TractorEnquiry.Status.EXPIRED)
    listings = filter_document_eligible(TractorListing.objects.filter(
        active=True,
        status=Listing.Status.APPROVED,
        dealer__account_status=User.AccountStatus.APPROVED,
    ).select_related("dealer"), "dealer").filter(
        dealer_id__in=eligible_dealer_ids(User.Role.TRACTOR_DEALER)
    )
    brand = request.GET.get("brand", "").strip()[:100]
    condition = request.GET.get("type", "").strip()
    district = request.GET.get("district", "").strip()[:80]
    search = request.GET.get("q", "").strip()[:100]
    if brand:
        listings = listings.filter(brand__icontains=brand)
    if condition in TractorListing.Condition.values:
        listings = listings.filter(condition=condition)
    if district:
        listings = listings.filter(district__icontains=district)
    if search:
        listings = listings.filter(Q(brand__icontains=search) | Q(model_name__icontains=search))
    for query_key, lookup in (("min_hp", "horsepower__gte"), ("max_hp", "horsepower__lte")):
        raw_hp = request.GET.get(query_key, "").strip()
        if raw_hp:
            if raw_hp.isdigit():
                listings = listings.filter(**{lookup: int(raw_hp)})
            else:
                messages.error(request, _("Enter a whole-number horsepower filter."))
    listings = _dealer_price_filter(listings, request)
    comparison_ids = request.GET.getlist("compare")[:3]
    comparison_ids = [value for value in comparison_ids if value.isdigit()]
    comparisons = listings.filter(pk__in=comparison_ids) if comparison_ids else TractorListing.objects.none()
    return render(request, "market/tractor_board.html", {
        "listings": listings,
        "filters": request.GET,
        "comparisons": comparisons,
        "comparison_ids": comparison_ids,
    })


def equipment_board(request):
    EquipmentOrder.objects.filter(
        status=EquipmentOrder.Status.REQUESTED,
        expires_at__lte=timezone.now(),
    ).update(status=EquipmentOrder.Status.EXPIRED)
    listings = filter_document_eligible(EquipmentListing.objects.filter(
        active=True,
        status=Listing.Status.APPROVED,
        dealer__account_status=User.AccountStatus.APPROVED,
    ).select_related("dealer"), "dealer").filter(
        dealer_id__in=eligible_dealer_ids(User.Role.EQUIPMENT_DEALER)
    )
    brand = request.GET.get("brand", "").strip()[:100]
    category = request.GET.get("category", "").strip()
    listing_type = request.GET.get("type", "").strip()
    hp = request.GET.get("hp", "").strip()[:30]
    district = request.GET.get("district", "").strip()[:80]
    if brand:
        listings = listings.filter(brand__icontains=brand)
    if category in EquipmentListing.Category.values:
        listings = listings.filter(category=category)
    if listing_type in EquipmentListing.ListingType.values:
        listings = listings.filter(listing_type=listing_type)
    if hp:
        listings = listings.filter(compatible_tractor_hp__icontains=hp)
    if district:
        listings = listings.filter(district__icontains=district)
    listings = _dealer_price_filter(listings, request)
    return render(request, "market/equipment_board.html", {
        "listings": listings,
        "filters": request.GET,
        "categories": EquipmentListing.Category.choices,
    })


@login_required
@require_GET
def dealer_invoice(request, kind, object_id):
    if kind == "tractor":
        record = get_object_or_404(
            TractorEnquiry.objects.select_related("listing__dealer", "farmer"),
            pk=object_id,
            status__in=[TractorEnquiry.Status.BOOKED, TractorEnquiry.Status.SOLD],
        )
        dealer = record.listing.dealer
        if request.user.pk not in {dealer.pk, record.farmer_id}:
            raise PermissionDenied
        return render(
            request,
            "market/dealer_invoice.html",
            {"kind": "tractor", "record": record, "dealer": dealer},
        )
    if kind == "equipment":
        record = get_object_or_404(
            EquipmentOrder.objects.select_related("listing__dealer", "buyer"),
            pk=object_id,
            status__in=[
                EquipmentOrder.Status.ACCEPTED,
                EquipmentOrder.Status.DELIVERED,
                EquipmentOrder.Status.RETURNED,
            ],
        )
        dealer = record.listing.dealer
        if request.user.pk not in {dealer.pk, record.buyer_id}:
            raise PermissionDenied
        return render(
            request,
            "market/dealer_invoice.html",
            {"kind": "equipment", "record": record, "dealer": dealer},
        )
    raise Http404


@role_required(User.Role.FARMER)
@require_POST
def tractor_enquiry_create(request, listing_id):
    listing = get_object_or_404(
        filter_document_eligible(TractorListing.objects.filter(
            active=True,
            status=Listing.Status.APPROVED,
            dealer__account_status=User.AccountStatus.APPROVED,
        ), "dealer").filter(
            dealer_id__in=eligible_dealer_ids(User.Role.TRACTOR_DEALER)
        ),
        pk=listing_id,
    )
    if listing.dealer_id == request.user.pk:
        raise PermissionDenied
    form = TractorEnquiryForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Choose an enquiry, test drive or quotation request."))
        return redirect("tractor_board")
    enquiry = TractorEnquiry.objects.create(
        listing=listing,
        farmer=request.user,
        request_type=form.cleaned_data["request_type"],
        message=form.cleaned_data["message"],
    )
    notify(listing.dealer, lambda: f"New {enquiry.get_request_type_display().lower()} for {listing}.")
    messages.success(request, _("Your request was sent. Dealer contact details appear after acceptance."))
    return redirect("dashboard")


@role_required(User.Role.FARMER, User.Role.TRACTOR_DEALER)
@require_POST
def tractor_enquiry_action(request, enquiry_id):
    form = TractorEnquiryActionForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Check the dealer response details and try again."))
        return redirect("dashboard")
    action = form.cleaned_data["action"]
    with transaction.atomic():
        enquiry = get_object_or_404(
            TractorEnquiry.objects.select_for_update().select_related("listing", "farmer"),
            pk=enquiry_id,
        )
        if (
            enquiry.status == TractorEnquiry.Status.REQUESTED
            and enquiry.expires_at <= timezone.now()
        ):
            enquiry.status = TractorEnquiry.Status.EXPIRED
            enquiry.save(update_fields=["status"])
            messages.error(request, _("This request expired before the dealer responded."))
            return redirect("dashboard")
        if action == "book":
            if request.user.pk != enquiry.farmer_id or enquiry.status != TractorEnquiry.Status.QUOTED:
                raise PermissionDenied
            listing = TractorListing.objects.select_for_update().get(pk=enquiry.listing_id)
            if not listing.active or listing.stock < 1 or not has_required_documents(listing.dealer):
                messages.error(request, _("This tractor is no longer available to book."))
                return redirect("dashboard")
            listing.stock -= 1
            if listing.stock == 0:
                listing.active = False
            listing.save(update_fields=["stock", "active"])
            enquiry.status = TractorEnquiry.Status.BOOKED
        else:
            if (
                request.user.role != User.Role.TRACTOR_DEALER
                or enquiry.listing.dealer_id != request.user.pk
            ):
                raise PermissionDenied
            if not has_required_documents(request.user):
                raise PermissionDenied(
                    _("Current Super Admin-approved documents are required to manage tractor requests.")
                )
            if action == "accept" and enquiry.status == TractorEnquiry.Status.REQUESTED:
                enquiry.status = TractorEnquiry.Status.ACCEPTED
            elif action == "reject" and enquiry.status in {
                TractorEnquiry.Status.REQUESTED, TractorEnquiry.Status.ACCEPTED
            }:
                if not form.cleaned_data["reason"].strip():
                    messages.error(request, _("Give a reason when rejecting a request."))
                    return redirect("dashboard")
                enquiry.status = TractorEnquiry.Status.REJECTED
                enquiry.status_reason = form.cleaned_data["reason"].strip()
            elif action == "quote" and enquiry.status in {
                TractorEnquiry.Status.REQUESTED, TractorEnquiry.Status.ACCEPTED
            }:
                quote = form.cleaned_data["quoted_price"]
                deposit = form.cleaned_data["booking_deposit"]
                if not quote or not deposit or deposit >= quote:
                    messages.error(request, _("Enter a valid quotation and a smaller booking deposit."))
                    return redirect("dashboard")
                enquiry.quoted_price = quote
                enquiry.booking_deposit = deposit
                enquiry.status = TractorEnquiry.Status.QUOTED
            elif (
                action == "schedule"
                and enquiry.status in {TractorEnquiry.Status.REQUESTED, TractorEnquiry.Status.ACCEPTED}
                and enquiry.request_type == TractorEnquiry.RequestType.TEST_DRIVE
            ):
                scheduled_at = form.cleaned_data["scheduled_at"]
                if not scheduled_at or scheduled_at <= timezone.now():
                    messages.error(request, _("Schedule the test drive for a future time."))
                    return redirect("dashboard")
                enquiry.scheduled_at = scheduled_at
                enquiry.status = TractorEnquiry.Status.SCHEDULED
            elif (
                action == "record_deposit"
                and enquiry.status == TractorEnquiry.Status.BOOKED
                and not enquiry.deposit_received
            ):
                enquiry.deposit_received = True
            elif (
                action == "sold"
                and enquiry.status == TractorEnquiry.Status.BOOKED
                and enquiry.deposit_received
            ):
                enquiry.status = TractorEnquiry.Status.SOLD
            else:
                raise PermissionDenied
        enquiry.save()
    recipient = enquiry.listing.dealer if request.user.pk == enquiry.farmer_id else enquiry.farmer
    notify(recipient, lambda: f"Tractor request status: {enquiry.get_status_display()}.")
    messages.success(request, _("Tractor request updated."))
    return redirect("dashboard")


@login_required
@require_GET
def tractor_private_document_download(request, listing_id, document_kind):
    listing = get_object_or_404(TractorListing, pk=listing_id)
    permitted = (
        request.user.pk == listing.dealer_id
        or is_super_admin(request.user)
        or (
            request.user.role == User.Role.AREA_ADMIN
            and object_matches_area(request.user, listing.district, listing.dealer.pincode)
        )
        or TractorEnquiry.objects.filter(
            listing=listing,
            farmer=request.user,
            status__in=[
                TractorEnquiry.Status.ACCEPTED,
                TractorEnquiry.Status.QUOTED,
                TractorEnquiry.Status.SCHEDULED,
                TractorEnquiry.Status.BOOKED,
                TractorEnquiry.Status.SOLD,
            ],
        ).exists()
    )
    if not permitted:
        raise PermissionDenied
    if document_kind == "rc":
        public_id, file_format = listing.rc_document_id, listing.rc_document_format
        resource_type = listing.rc_document_resource_type
    elif document_kind == "insurance":
        public_id, file_format = listing.insurance_document_id, listing.insurance_document_format
        resource_type = listing.insurance_document_resource_type
    else:
        raise Http404
    if not public_id or not file_format:
        raise Http404
    return _private_cloudinary_download(public_id, file_format, resource_type)


@role_required(User.Role.FARMER)
@require_POST
def equipment_order_create(request, listing_id):
    listing = get_object_or_404(
        filter_document_eligible(EquipmentListing.objects.filter(
            active=True,
            status=Listing.Status.APPROVED,
            dealer__account_status=User.AccountStatus.APPROVED,
        ), "dealer").filter(
            dealer_id__in=eligible_dealer_ids(User.Role.EQUIPMENT_DEALER)
        ),
        pk=listing_id,
    )
    if listing.dealer_id == request.user.pk:
        raise PermissionDenied
    form = EquipmentOrderForm(request.POST, listing=listing)
    if not form.is_valid():
        messages.error(request, _("Enter a valid quantity and, for rentals, a valid date range."))
        return redirect("equipment_board")
    order = form.save(commit=False)
    order.listing = listing
    order.buyer = request.user
    order.unit_price = listing.price
    order.total = listing.price * order.quantity
    order.deposit_total = listing.deposit * order.quantity
    order.save()
    notify(listing.dealer, lambda: f"New equipment {listing.get_listing_type_display().lower()} request.")
    messages.success(request, _("Your request was sent to the dealer."))
    return redirect("dashboard")


@role_required(User.Role.FARMER, User.Role.EQUIPMENT_DEALER)
@require_POST
def equipment_order_action(request, order_id):
    form = EquipmentOrderActionForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Choose a valid order action."))
        return redirect("dashboard")
    action = form.cleaned_data["action"]
    initial = get_object_or_404(EquipmentOrder, pk=order_id)
    with transaction.atomic():
        listing = get_object_or_404(
            EquipmentListing.objects.select_for_update(),
            pk=initial.listing_id,
        )
        order = get_object_or_404(
            EquipmentOrder.objects.select_for_update().select_related("buyer"),
            pk=order_id,
            listing=listing,
        )
        if (
            order.status == EquipmentOrder.Status.REQUESTED
            and order.expires_at <= timezone.now()
        ):
            order.status = EquipmentOrder.Status.EXPIRED
            order.save(update_fields=["status"])
            messages.error(request, _("This request expired before the dealer responded."))
            return redirect("dashboard")
        if action == "cancel":
            if request.user.pk != order.buyer_id or order.status != EquipmentOrder.Status.REQUESTED:
                raise PermissionDenied
            order.status = EquipmentOrder.Status.CANCELLED
        else:
            if request.user.role != User.Role.EQUIPMENT_DEALER or listing.dealer_id != request.user.pk:
                raise PermissionDenied
            if action == "reject" and order.status == EquipmentOrder.Status.REQUESTED:
                reason = form.cleaned_data["reason"].strip()
                if not reason:
                    messages.error(request, _("Give a reason when rejecting an equipment request."))
                    return redirect("dashboard")
                order.status = EquipmentOrder.Status.REJECTED
                order.status_reason = reason
            elif action == "accept" and order.status == EquipmentOrder.Status.REQUESTED:
                if (
                    not listing.active
                    or listing.status != Listing.Status.APPROVED
                    or not has_required_documents(listing.dealer)
                ):
                    raise PermissionDenied
                if listing.listing_type == EquipmentListing.ListingType.SALE:
                    if listing.stock < order.quantity:
                        messages.error(request, _("There is not enough stock to accept this order."))
                        return redirect("dashboard")
                    listing.stock -= order.quantity
                    if listing.stock == 0:
                        listing.active = False
                    listing.save(update_fields=["stock", "active"])
                else:
                    overlapping = EquipmentOrder.objects.filter(
                        listing=listing,
                        status__in=[
                            EquipmentOrder.Status.ACCEPTED,
                            EquipmentOrder.Status.DELIVERED,
                        ],
                        rental_start__lt=order.rental_end,
                        rental_end__gt=order.rental_start,
                    ).exclude(pk=order.pk).aggregate(quantity=Sum("quantity"))["quantity"] or 0
                    if overlapping + order.quantity > listing.stock:
                        messages.error(request, _("Those dates exceed the equipment available for rent."))
                        return redirect("dashboard")
                order.status = EquipmentOrder.Status.ACCEPTED
            elif action == "delivered" and order.status == EquipmentOrder.Status.ACCEPTED:
                order.status = EquipmentOrder.Status.DELIVERED
            elif (
                action == "returned"
                and listing.listing_type == EquipmentListing.ListingType.RENT
                and order.status == EquipmentOrder.Status.DELIVERED
            ):
                order.status = EquipmentOrder.Status.RETURNED
            else:
                raise PermissionDenied
        order.save(update_fields=["status", "status_reason"])
    recipient = listing.dealer if request.user.pk == order.buyer_id else order.buyer
    notify(recipient, lambda: f"Equipment order status: {order.get_status_display()}.")
    messages.success(request, _("Equipment order updated."))
    return redirect("dashboard")


@role_required(User.Role.TRACTOR_DEALER, User.Role.EQUIPMENT_DEALER)
@require_POST
def dealer_stock_update(request, kind, listing_id):
    form = DealerStockForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Enter a whole-number stock amount from 0 to 32767."))
        return redirect("dashboard")
    if kind == "tractor" and request.user.role == User.Role.TRACTOR_DEALER:
        listing = get_object_or_404(TractorListing, pk=listing_id, dealer=request.user)
    elif kind == "equipment" and request.user.role == User.Role.EQUIPMENT_DEALER:
        listing = get_object_or_404(EquipmentListing, pk=listing_id, dealer=request.user)
    else:
        raise PermissionDenied
    listing.stock = form.cleaned_data["stock"]
    listing.active = (
        listing.stock > 0
        and listing.status == Listing.Status.APPROVED
        and request.user.account_status == User.AccountStatus.APPROVED
        and has_required_documents(request.user)
    )
    listing.save(update_fields=["stock", "active"])
    messages.success(request, _("Inventory stock was updated."))
    return redirect("dashboard")


def marketplace(request):
    listings = filter_document_eligible(Listing.objects.filter(
        active=True,
        status=Listing.Status.APPROVED,
        seller__account_status=User.AccountStatus.APPROVED,
    ).select_related("seller"), "seller")
    if request.user.is_authenticated:
        listings = listings.exclude(seller=request.user)
    search = request.GET.get("q", "").strip()[:100]
    category = request.GET.get("category", "")
    district = request.GET.get("district", "").strip()[:80]
    if search:
        listings = listings.filter(Q(title__icontains=search) | Q(description__icontains=search))
    if category in Listing.Category.values:
        listings = listings.filter(category=category)
    if district:
        listings = listings.filter(district__icontains=district)
    for query_key, lookup, label in (
        ("min_price", "price__gte", _("minimum")),
        ("max_price", "price__lte", _("maximum")),
    ):
        raw_price = request.GET.get(query_key, "").strip()
        if not raw_price:
            continue
        try:
            price = Decimal(raw_price)
        except (InvalidOperation, ValueError):
            messages.error(
                request,
                _("Enter a valid %(label)s price.") % {"label": label},
            )
            continue
        if not price.is_finite() or price < 0:
            messages.error(
                request,
                _("Enter a valid %(label)s price.") % {"label": label},
            )
            continue
        listings = listings.filter(**{lookup: price})
    return render(
        request,
        "market/marketplace.html",
        {
            "listings": listings,
            "categories": Listing.Category.choices,
            "filters": request.GET,
            "document_gate": (
                document_gate_for(request.user)
                if request.user.is_authenticated and request.user.role in SELLER_ROLES
                else []
            ),
            "can_create_listings": (
                has_required_documents(request.user)
                if request.user.is_authenticated and request.user.role in SELLER_ROLES
                else False
            ),
        },
    )


@role_required(*SELLER_ROLES)
@require_GET
def my_listings(request):
    listings = Listing.objects.filter(seller=request.user).order_by("-created_at")
    search = request.GET.get("q", "").strip()[:100]
    status = request.GET.get("status", "")
    category = request.GET.get("category", "")
    if search:
        listings = listings.filter(Q(title__icontains=search) | Q(district__icontains=search))
    if status == "hidden":
        listings = listings.filter(status=Listing.Status.APPROVED, active=False)
    elif status == "out_of_stock":
        listings = listings.filter(status=Listing.Status.APPROVED, quantity__lte=0)
    elif status in Listing.Status.values:
        listings = listings.filter(status=status)
    if category in Listing.Category.values:
        listings = listings.filter(category=category)
    page = Paginator(listings, 20).get_page(request.GET.get("page"))
    listing_ids = [str(listing.pk) for listing in page.object_list]
    listing_history = {}
    for event in AdminAuditLog.objects.filter(
        target_type="Listing",
        target_id__in=listing_ids,
    ).select_related("actor"):
        listing_history.setdefault(event.target_id, []).append(event)
    for listing in page.object_list:
        listing.history_events = listing_history.get(str(listing.pk), [])
    return render(
        request,
        "market/my_listings.html",
        {
            "listings": page,
            "search": search,
            "status_filter": status,
            "category_filter": category,
            "statuses": [
                *Listing.Status.choices,
                ("hidden", _("Hidden")),
                ("out_of_stock", _("Out of stock")),
            ],
            "categories": Listing.Category.choices,
        },
    )


def _listing_media_assets(listing):
    assets = listing.media_assets or []
    if assets:
        return [
            {
                **asset,
                **(
                    {
                        "poster_url": asset.get("secure_url", "").replace(
                            "/video/upload/", "/video/upload/so_0/"
                        ).rsplit(".", 1)[0] + ".jpg"
                    }
                    if asset.get("resource_type") == "video"
                    and asset.get("secure_url")
                    and not asset.get("poster_url")
                    else {}
                ),
            }
            for asset in assets
            if isinstance(asset, dict)
        ]
    if not listing.image_url:
        return []
    resource_type = "video" if listing.media_type == Listing.MediaType.VIDEO else "image"
    parsed = urlsplit(listing.image_url)
    public_id = ""
    marker = f"/{resource_type}/upload/"
    if parsed.scheme == "https" and parsed.hostname == "res.cloudinary.com" and marker in parsed.path:
        path = parsed.path.split(marker, 1)[1]
        parts = path.split("/")
        if parts and parts[0].startswith("v") and parts[0][1:].isdigit():
            parts.pop(0)
        if parts:
            parts[-1] = parts[-1].rsplit(".", 1)[0]
            public_id = "/".join(parts)
    if not public_id:
        public_id = f"legacy:{hashlib.sha256(listing.image_url.encode()).hexdigest()}"
    return [{
        "public_id": public_id,
        "secure_url": listing.image_url,
        "resource_type": resource_type,
        "format": "",
        "bytes": 0,
        **(
            {
                "poster_url": listing.image_url.replace(
                    "/video/upload/", "/video/upload/so_0/"
                ).rsplit(".", 1)[0] + ".jpg"
            }
            if resource_type == "video"
            else {}
        ),
    }]


def _listing_primary_media_values(media_assets):
    primary = next(
        (asset for asset in media_assets if asset.get("resource_type") == "image"),
        None,
    ) or next(
        (asset for asset in media_assets if asset.get("resource_type") == "video"),
        None,
    )
    if not primary:
        return "", Listing.MediaType.IMAGE
    media_type = (
        Listing.MediaType.VIDEO
        if primary.get("resource_type") == "video"
        else Listing.MediaType.IMAGE
    )
    return primary.get("secure_url", ""), media_type


def _set_listing_primary_media(listing, media_assets):
    listing.image_url, listing.media_type = _listing_primary_media_values(media_assets)


def _schedule_listing_media_cleanup(assets):
    public_ids = [
        asset.get("public_id")
        for asset in assets
        if isinstance(asset, dict) and asset.get("public_id")
    ]
    if public_ids:
        transaction.on_commit(lambda: delete_unreferenced_listing_media(public_ids))


def _validated_listing_media(request, user, existing_assets, listing_id=None):
    raw_assets = request.POST.get("media_assets")
    if raw_assets in (None, ""):
        submitted_ids = [asset.get("public_id") for asset in existing_assets]
    else:
        try:
            submitted_ids = json.loads(raw_assets)
        except (TypeError, json.JSONDecodeError) as error:
            raise ValidationError(_("The selected media list is invalid. Reload the form and try again.")) from error
    folder = (
        f"innovatefarm/{user.pk}/listing-media/{listing_id}"
        if listing_id
        else f"innovatefarm/{user.pk}/listing-drafts"
    )
    return verify_listing_media_assets(user, submitted_ids, existing_assets, folder)


def _listing_revision_values(listing):
    return {
        "title": listing.title,
        "description": listing.description,
        "category": listing.category,
        "price": str(listing.price),
        "unit": listing.unit,
        "district": listing.district,
        "media_assets": _listing_media_assets(listing),
    }


def _record_listing_history(
    request,
    actor,
    listing,
    action,
    summary,
    *,
    reason="",
    old_values=None,
    new_values=None,
    extra_details=None,
):
    details = {
        "reason": reason,
        "old_values": old_values or {},
        "new_values": new_values or {},
    }
    details.update(extra_details or {})
    return AdminAuditLog.objects.create(
        actor=actor,
        action=action,
        target_type="Listing",
        target_id=str(listing.pk),
        summary=summary[:500],
        details=details,
        ip_address=request.META.get("REMOTE_ADDR"),
    )


@role_required(*SELLER_ROLES)
@require_http_methods(["GET", "POST"])
def listing_create(request):
    blocked = require_listing_documents(request)
    if blocked:
        return blocked
    form = ListingForm(request.POST or None)
    media_assets = []
    if request.method == "POST":
        valid_form = form.is_valid()
        try:
            media_assets = _validated_listing_media(request, request.user, [])
        except ValidationError as error:
            form.add_error(None, "; ".join(error.messages))
        if valid_form and not form.errors:
            listing = form.save(commit=False)
            listing.seller = request.user
            listing.media_assets = media_assets
            _set_listing_primary_media(listing, media_assets)
            listing.status = Listing.Status.PENDING
            listing.active = False
            listing.verified = False
            listing.save()
            _record_listing_history(
                request,
                request.user,
                listing,
                "seller_listing_created",
                f"Seller created listing #{listing.pk}.",
                new_values=_listing_revision_values(listing),
            )
            notify_super_admins(
                lambda: _("A product listing is waiting for Super Admin review.")
            )
            notify(
                request.user,
                lambda: _("Your product listing was submitted for Super Admin review."),
                "/dashboard/",
            )
            messages.success(request, _("Your listing is awaiting administrator approval."))
            return redirect("dashboard")
    return render(
        request,
        "market/form_page.html",
        {
            "form": form,
            "title": _("Create a listing"),
            "listing_media_assets": media_assets,
            "listing_media_json": json.dumps(media_assets),
            "media_upload_mode": "listing",
            "listing_signature_url": reverse("listing_media_upload_signature"),
            "cloudinary_configured": bool(settings.CLOUDINARY_URL),
        },
    )


@role_required(*SELLER_ROLES)
@require_http_methods(["GET", "POST"])
def listing_edit(request, listing_id):
    blocked = require_listing_documents(request)
    if blocked:
        return blocked
    listing = get_object_or_404(Listing, pk=listing_id, seller=request.user)
    form = ListingRevisionForm(
        request.POST or None,
        instance=listing,
        initial=listing.pending_changes or None,
    )
    current_assets = _listing_media_assets(listing)
    listing_media_assets = current_assets
    if request.method == "POST" and listing.pending_changes:
        form.add_error(None, _("Changes are already pending Super Admin approval."))
    if request.method == "POST" and not listing.pending_changes:
        valid_form = form.is_valid()
        try:
            media_assets = _validated_listing_media(request, request.user, current_assets, listing.pk)
            listing_media_assets = media_assets
        except ValidationError as error:
            form.add_error(None, "; ".join(error.messages))
            media_assets = current_assets
        if valid_form and not form.errors:
            changes = {
                field_name: str(value) if isinstance(value, Decimal) else value
                for field_name, value in form.cleaned_data.items()
                if field_name in {
                    "title", "description", "category", "price", "unit", "district",
                }
            }
            changes["media_assets"] = media_assets
            primary_url, primary_type = _listing_primary_media_values(media_assets)
            changes["image_url"] = primary_url
            changes["media_type"] = primary_type
            submitted = False
            with transaction.atomic():
                locked_listing = Listing.objects.select_for_update().get(
                    pk=listing.pk, seller=request.user
                )
                if locked_listing.pending_changes:
                    form.add_error(None, _("Changes are already pending Super Admin approval."))
                else:
                    old_values = _listing_revision_values(locked_listing)
                    locked_listing.pending_changes = changes
                    locked_listing.pending_reason = ""
                    locked_listing.pending_actor = request.user
                    locked_listing.pending_submitted_at = timezone.now()
                    locked_listing.save(update_fields=[
                        "pending_changes", "pending_reason", "pending_actor",
                        "pending_submitted_at",
                    ])
                    _record_listing_history(
                        request,
                        request.user,
                        locked_listing,
                        "seller_listing_revision_requested",
                        f"Seller submitted changes for listing #{locked_listing.pk}.",
                        old_values=old_values,
                        new_values=changes,
                    )
                    submitted = True
            if submitted:
                notify_super_admins(
                    lambda: _("An edited product listing is waiting for Super Admin review.")
                )
                notify(
                    request.user,
                    lambda: _("Your edited product listing was submitted for Super Admin review."),
                    "/my-listings/",
                )
                messages.success(request, _("Your listing changes are awaiting administrator approval."))
                return redirect("my_listings")
    if listing.pending_changes:
        listing_media_assets = listing.pending_changes.get("media_assets", listing_media_assets)
    return render(
        request,
        "market/form_page.html",
        {
            "form": form,
            "title": _("Edit listing"),
            "listing": listing,
            "listing_media_assets": listing_media_assets,
            "listing_media_json": json.dumps(listing_media_assets),
            "media_upload_mode": "listing",
            "listing_signature_url": reverse("listing_media_upload_signature"),
            "cloudinary_configured": bool(settings.CLOUDINARY_URL),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def admin_listing_edit(request, listing_id):
    listing = admin_editable_listing(request.user, listing_id)
    if listing.pending_changes:
        messages.info(
            request,
            _("This listing already has changes pending approval. Wait for the current review before editing it."),
        )
        return redirect(
            "area_admin_record_detail",
            kind="listing",
            object_id=listing.pk,
        ) if request.user.role == User.Role.AREA_ADMIN else redirect(
            "super_admin_review",
            kind="listing",
            object_id=listing.pk,
        )

    form = AdminListingRevisionForm(
        request.POST if request.method == "POST" else None,
        instance=listing,
    )
    current_assets = _listing_media_assets(listing)
    listing_media_assets = current_assets
    media_assets = current_assets
    if request.method == "POST":
        valid_form = form.is_valid()
        try:
            media_assets = _validated_listing_media(
                request,
                listing.seller,
                current_assets,
                listing.pk,
            )
            listing_media_assets = media_assets
        except ValidationError as error:
            form.add_error(None, "; ".join(error.messages))
        if valid_form and not form.errors:
            proposed_changes = {
                field: str(value) if isinstance(value, Decimal) else value
                for field, value in form.cleaned_data.items()
                if field in {
                    "title", "description", "category", "price", "unit", "district",
                }
            }
            proposed_changes["media_assets"] = media_assets
            primary_url, primary_type = _listing_primary_media_values(media_assets)
            proposed_changes["image_url"] = primary_url
            proposed_changes["media_type"] = primary_type
            reason = form.cleaned_data["reason"].strip()
            area_admin_edit = request.user.role == User.Role.AREA_ADMIN
            conflict = False
            with transaction.atomic():
                locked_listing = admin_editable_listing(request.user, listing.pk)
                locked_listing = Listing.objects.select_for_update().get(pk=locked_listing.pk)
                if locked_listing.pending_changes:
                    conflict = True
                    existing_public_ids = {
                        asset.get("public_id")
                        for asset in _listing_media_assets(locked_listing)
                    }
                    _schedule_listing_media_cleanup(
                        [
                            asset for asset in media_assets
                            if asset.get("public_id") not in existing_public_ids
                        ]
                    )
                else:
                    old_values = _listing_revision_values(locked_listing)
                    new_values = {
                        key: value
                        for key, value in proposed_changes.items()
                        if key in old_values
                    }
                    if area_admin_edit:
                        locked_listing.pending_changes = proposed_changes
                        locked_listing.pending_reason = reason
                        locked_listing.pending_actor = request.user
                        locked_listing.pending_submitted_at = timezone.now()
                        locked_listing.save(update_fields=[
                            "pending_changes",
                            "pending_reason",
                            "pending_actor",
                            "pending_submitted_at",
                        ])
                        _record_listing_history(
                            request,
                            request.user,
                            locked_listing,
                            "area_admin_listing_revision_requested",
                            f"Area Administrator requested changes to listing #{locked_listing.pk}.",
                            reason=reason,
                            old_values=old_values,
                            new_values=new_values,
                        )
                    else:
                        for field in (
                            "title", "description", "category", "price", "unit", "district",
                        ):
                            setattr(locked_listing, field, form.cleaned_data[field])
                        locked_listing.media_assets = media_assets
                        _set_listing_primary_media(locked_listing, media_assets)
                        locked_listing.save(update_fields=[
                            "title", "description", "category", "price", "unit",
                            "district", "media_assets", "image_url", "media_type",
                        ])
                        _schedule_listing_media_cleanup(
                            [
                                asset
                                for asset in old_values["media_assets"]
                                if asset.get("public_id") not in {
                                    item.get("public_id") for item in media_assets
                                }
                            ]
                        )
                        _record_listing_history(
                            request,
                            request.user,
                            locked_listing,
                            "super_admin_listing_edited",
                            f"Super Admin edited listing #{locked_listing.pk}.",
                            reason=reason,
                            old_values=old_values,
                            new_values=new_values,
                        )
            if conflict:
                messages.info(
                    request,
                    _("This listing already has changes pending approval. Wait for the current review before editing it."),
                )
                return redirect(
                    "area_admin_record_detail",
                    kind="listing",
                    object_id=listing.pk,
                ) if area_admin_edit else redirect(
                    "super_admin_review",
                    kind="listing",
                    object_id=listing.pk,
                )
            if area_admin_edit:
                notify(
                    listing.seller,
                    lambda: _(
                        "An Area Administrator requested changes to your listing. Reason: %(reason)s"
                    ) % {"reason": reason},
                    "/my-listings/",
                )
                notify_super_admins(
                    lambda: _(
                        "An Area Administrator requested a listing revision. Reason: %(reason)s"
                    ) % {"reason": reason},
                    reverse(
                        "super_admin_review",
                        kwargs={"kind": "listing", "object_id": listing.pk},
                    ),
                )
                messages.success(
                    request,
                    _("Listing changes were sent to the Super Admin for approval."),
                )
            else:
                notify(
                    listing.seller,
                    lambda: _(
                        "The Super Admin updated your listing. Reason: %(reason)s"
                    ) % {"reason": reason},
                    "/my-listings/",
                )
                messages.success(request, _("The listing was updated."))
            return redirect(
                "area_admin_record_detail",
                kind="listing",
                object_id=listing.pk,
            ) if area_admin_edit else redirect(
                "super_admin_review",
                kind="listing",
                object_id=listing.pk,
            )
    return render(
        request,
        "market/form_page.html",
        {
            "form": form,
            "title": _("Edit listing"),
            "listing": listing,
            "listing_media_assets": listing_media_assets,
            "listing_media_json": json.dumps(listing_media_assets),
            "media_upload_mode": "listing",
            "listing_signature_url": reverse("listing_media_upload_signature"),
            "cloudinary_configured": bool(settings.CLOUDINARY_URL),
            "cancel_url": (
                reverse("area_admin_record_detail", kwargs={"kind": "listing", "object_id": listing.pk})
                if request.user.role == User.Role.AREA_ADMIN
                else reverse("super_admin_review", kwargs={"kind": "listing", "object_id": listing.pk})
            ),
        },
    )


@role_required(*SELLER_ROLES)
@require_POST
def listing_stock_adjust(request, listing_id):
    blocked = require_listing_documents(request)
    if blocked:
        return blocked
    listing = get_object_or_404(Listing, pk=listing_id, seller=request.user)
    if listing.status != Listing.Status.APPROVED:
        messages.error(request, _("Stock can be adjusted only for an approved listing."))
        return redirect("my_listings")
    try:
        adjustment = Decimal(request.POST.get("quantity", ""))
        if not adjustment.is_finite() or adjustment == 0:
            raise InvalidOperation
        StockMovement._meta.get_field("quantity").clean(adjustment, None)
    except (InvalidOperation, ValueError, ValidationError):
        messages.error(request, _("Enter a non-zero valid stock adjustment."))
        return redirect("my_listings")
    reason = request.POST.get("reason", "").strip()
    if not reason or len(reason) > 500:
        messages.error(request, _("Enter a reason of 1 to 500 characters for the stock adjustment."))
        return redirect("my_listings")
    with transaction.atomic():
        listing = Listing.objects.select_for_update().get(pk=listing.pk, seller=request.user)
        if listing.quantity + adjustment < 0:
            messages.error(request, _("The adjustment cannot reduce stock below zero."))
            return redirect("my_listings")
        listing.quantity += adjustment
        listing.save(update_fields=["quantity"])
        StockMovement.objects.create(
            listing=listing,
            quantity=adjustment,
            movement_type=StockMovement.Type.ADJUSTMENT,
            reason=reason,
        )
        AdminAuditLog.objects.create(
            actor=request.user,
            action="seller_stock_adjusted",
            target_type="Listing",
            target_id=str(listing.pk),
            summary=f"Seller adjusted listing #{listing.pk} stock by {adjustment}.",
            details={"quantity": str(adjustment), "reason": reason},
            ip_address=request.META.get("REMOTE_ADDR"),
        )
    messages.success(request, _("Inventory stock was updated."))
    return redirect("my_listings")


@login_required
@require_POST
def order_create(request, listing_id):
    if request.user.role not in MARKETPLACE_BUYER_ROLES:
        raise PermissionDenied
    order = None
    method = request.POST.get("payment_method", Order.PaymentMethod.COD)
    try:
        quantity = Decimal(request.POST.get("quantity", "0"))
        if method not in Order.PaymentMethod.values:
            raise ValidationError(_("Choose a supported payment method."))
        if method == Order.PaymentMethod.RAZORPAY and (
            not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET
        ):
            raise ServiceError(
                _("Razorpay is not configured. Choose cash on delivery or contact the site administrator."))
        order = create_order(
            listing_id=listing_id,
            buyer=request.user,
            quantity=quantity,
            payment_method=method,
        )
        if method == Order.PaymentMethod.RAZORPAY:
            payment = create_razorpay_order(order)
            return render(
                request,
                "market/payment_checkout.html",
                {"payment": payment, "order": order, "razorpay_key": settings.RAZORPAY_KEY_ID},
            )
    except (
        InvalidOperation,
        ValueError,
        ValidationError,
        ServiceError,
        razorpay.errors.BadRequestError,
        razorpay.errors.GatewayError,
        razorpay.errors.ServerError,
    ) as error:
        if order and method == Order.PaymentMethod.RAZORPAY:
            rollback_unpaid_order(order)
        message = error.messages[0] if isinstance(error, ValidationError) and error.messages else str(error)
        messages.error(request, message)
        return redirect("marketplace")
    messages.success(request, _("Order placed. The seller has been notified."))
    return redirect("dashboard")


@login_required
@require_POST
def order_status(request, order_id):
    try:
        order, refund = _update_order_status(
            order_id,
            request.user,
            request.POST.get("status", ""),
            request.POST.get("reason", "").strip()[:500],
        )
    except ValidationError as error:
        messages.error(request, error.messages[0] if error.messages else str(error))
        return redirect("dashboard")
    except OperationalError as error:
        if connection.vendor != "sqlite" or "locked" not in str(error).casefold():
            raise
        logger.warning("SQLite was busy during order transition for order %s", order_id)
        messages.error(request, _("The database is busy. Please retry updating this order."))
        return redirect("dashboard")
    if refund:
        try:
            initiate_order_refund(refund)
        except (ServiceError, razorpay.errors.BadRequestError, razorpay.errors.GatewayError, razorpay.errors.ServerError) as error:
            logger.exception("Could not initiate refund for order %s", order.pk)
            refund.status = OrderRefund.Status.FAILED
            refund.save(update_fields=["status", "updated_at"])
            messages.error(request, _("Order updated, but the refund request could not be confirmed: %(error)s") % {
                           "error": str(error)})
    _notify_order_parties(order)
    messages.success(request, _("Order status updated."))
    return redirect("dashboard")


def _update_order_status(order_id, actor, next_status, reason="", *, is_admin=False):
    refund = None
    with transaction.atomic():
        order = get_object_or_404(
            Order.objects.select_for_update().select_related("listing", "buyer", "seller"),
            pk=order_id,
        )
        cancellable = {
            Order.Status.PLACED,
            Order.Status.ACCEPTED,
            Order.Status.READY,
            Order.Status.OUT_FOR_DELIVERY,
        }
        seller_transitions = {
            (Order.Status.PLACED, Order.Status.ACCEPTED),
            (Order.Status.PLACED, Order.Status.REJECTED),
            (Order.Status.ACCEPTED, Order.Status.READY),
        }
        if next_status == Order.Status.CANCELLED and order.status == Order.Status.DELIVERED:
            raise ValidationError(_("Delivered orders cannot be cancelled."))
        if next_status == Order.Status.CANCELLED:
            allowed = (
                is_admin and order.status in cancellable
                or actor.pk in {order.buyer_id, order.seller_id} and order.status in cancellable
            )
        else:
            allowed = actor.pk == order.seller_id and (order.status, next_status) in seller_transitions
        if not allowed:
            raise PermissionDenied
        if next_status == Order.Status.REJECTED and not reason:
            raise ValidationError(_("A reason is required to reject an order."))
        if next_status == Order.Status.ACCEPTED:
            listing = Listing.objects.select_for_update().get(pk=order.listing_id)
            if StockMovement.objects.filter(
                order=order, movement_type=StockMovement.Type.ORDER_ACCEPTED
            ).exists():
                raise ValidationError(_("Stock has already been deducted for this order."))
            if not order.inventory_pre_reserved:
                changed = Listing.objects.filter(
                    pk=listing.pk, quantity__gte=order.quantity
                ).update(quantity=F("quantity") - order.quantity)
                if changed != 1:
                    raise ValidationError(_("There is not enough stock remaining to accept this order."))
            StockMovement.objects.create(
                listing=listing,
                order=order,
                quantity=-order.quantity,
                movement_type=StockMovement.Type.ORDER_ACCEPTED,
            )
            order.inventory_pre_reserved = False
        if next_status in {Order.Status.CANCELLED, Order.Status.REJECTED}:
            had_acceptance_movement = StockMovement.objects.filter(
                order=order, movement_type=StockMovement.Type.ORDER_ACCEPTED
            ).exists()
            if order.status in {
                Order.Status.ACCEPTED,
                Order.Status.READY,
                Order.Status.OUT_FOR_DELIVERY,
            } or order.inventory_pre_reserved:
                listing = Listing.objects.select_for_update().get(pk=order.listing_id)
                if order.status in {
                    Order.Status.ACCEPTED,
                    Order.Status.READY,
                    Order.Status.OUT_FOR_DELIVERY,
                } and not had_acceptance_movement:
                    raise ValidationError(_("The accepted order is missing its stock movement record."))
                movement, created = StockMovement.objects.get_or_create(
                    order=order,
                    movement_type=StockMovement.Type.ORDER_CANCELLED,
                    defaults={
                        "listing": listing,
                        "quantity": order.quantity,
                    },
                )
                if created:
                    Listing.objects.filter(pk=listing.pk).update(
                        quantity=F("quantity") + order.quantity
                    )
                order.inventory_pre_reserved = False
            order.payments.filter(status=Payment.Status.CREATED).update(status=Payment.Status.FAILED)
            paid_payment = order.payments.filter(status=Payment.Status.PAID).first()
            if paid_payment:
                refund, refund_created = OrderRefund.objects.get_or_create(
                    payment=paid_payment,
                    defaults={
                        "amount": paid_payment.amount,
                        "reason": reason or _("Order cancelled before delivery."),
                    },
                )
                paid_payment.status = Payment.Status.REFUND_PENDING
                paid_payment.save(update_fields=["status", "updated_at"])
            SellerLedger.objects.filter(order=order).delete()
            DeliveryTask.objects.filter(order=order).exclude(
                status=DeliveryTask.Status.DELIVERED
            ).update(status=DeliveryTask.Status.CANCELLED)
        order.status = next_status
        order.status_reason = reason if next_status in {
            Order.Status.CANCELLED,
            Order.Status.REJECTED,
        } else ""
        order.save(update_fields=["status", "status_reason", "inventory_pre_reserved"])
        if next_status == Order.Status.READY:
            DeliveryTask.objects.get_or_create(order=order)
        if is_admin:
            record_admin_action(
                actor,
                "order_cancelled",
                order,
                f"Cancelled order #{order.pk}; restored accepted stock if applicable.",
                details={"reason": reason},
            )
    return order, refund


def _notify_order_parties(order):
    def message():
        return f"Order #{order.pk} status: {order.get_status_display()}."

    notify(order.buyer, message)
    notify(order.seller, message)


@login_required
@require_POST
def super_admin_order_cancel(request, order_id):
    require_super_admin(request.user)
    try:
        order, refund = _update_order_status(
            order_id,
            request.user,
            Order.Status.CANCELLED,
            request.POST.get("reason", "").strip()[:500],
            is_admin=True,
        )
    except ValidationError as error:
        messages.error(request, error.messages[0] if error.messages else str(error))
        return redirect("super_admin_dashboard")
    if refund:
        try:
            initiate_order_refund(refund)
        except (ServiceError, razorpay.errors.BadRequestError, razorpay.errors.GatewayError, razorpay.errors.ServerError) as error:
            logger.exception("Could not initiate refund for order %s", order.pk)
            refund.status = OrderRefund.Status.FAILED
            refund.save(update_fields=["status", "updated_at"])
            messages.error(request, _("Order updated, but the refund request could not be confirmed: %(error)s") % {
                           "error": str(error)})
    _notify_order_parties(order)
    messages.success(request, _("Order status updated."))
    return redirect("super_admin_dashboard")


@login_required
@require_GET
def order_invoice(request, order_id):
    order = get_object_or_404(
        Order.objects.select_related("listing", "buyer", "seller"),
        Q(buyer=request.user) | Q(seller=request.user),
        pk=order_id,
    )
    return render(request, "market/invoice.html", {"order": order})


@role_required(User.Role.FARMER)
@require_http_methods(["GET", "POST"])
def job_create(request):
    form = JobForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        job = form.save(commit=False)
        job.farmer = request.user
        job.save()
        messages.success(request, _("Your farm job has been posted."))
        return redirect("job_board")
    return render(request, "market/form_page.html", {"form": form, "title": _("Post a farm job")})


def job_board(request):
    jobs = Job.objects.filter(status=Job.Status.OPEN).select_related("farmer")
    if request.user.is_authenticated and request.user.role == User.Role.WORKER:
        districts = [
            district.strip()
            for district in request.user.service_area.split(",")
            if district.strip()
        ]
        if not districts and request.user.district:
            districts = [request.user.district]
        area_filter = Q(pk__in=[])
        for area in districts:
            area_filter |= Q(district__iexact=area)
        jobs = jobs.filter(area_filter)
    district = request.GET.get("district", "").strip()[:80]
    if district:
        jobs = jobs.filter(district__icontains=district)
    return render(request, "market/job_board.html", {"jobs": jobs, "district": district})


@role_required(User.Role.WORKER)
@require_POST
def job_apply(request, job_id):
    job = get_object_or_404(Job, pk=job_id, status=Job.Status.OPEN)
    if not user_serves_district(request.user, job.district):
        raise PermissionDenied
    try:
        application, created = JobApplication.objects.get_or_create(
            job=job,
            worker=request.user,
            defaults={"message": request.POST.get("message", "").strip()[:1000]},
        )
    except IntegrityError:
        created = False
    if created:
        notify(job.farmer, lambda: f"{request.user.get_full_name()} applied for {job.title}.")
        messages.success(request, _("Your application has been sent."))
    else:
        messages.info(request, _("You have already applied for this job."))
    return redirect("job_board")


@role_required(User.Role.FARMER)
@require_POST
def job_select(request, application_id):
    with transaction.atomic():
        application = get_object_or_404(
            JobApplication.objects.select_related("job", "worker"),
            pk=application_id,
            job__farmer=request.user,
        )
        job = Job.objects.select_for_update().get(pk=application.job_id)
        application = JobApplication.objects.select_for_update().get(pk=application_id)
        selected = JobApplication.objects.filter(
            job=job, status=JobApplication.Status.SELECTED
        ).count()
        if job.status != Job.Status.OPEN or application.status != JobApplication.Status.APPLIED:
            messages.error(request, _("This application cannot be selected."))
        elif selected >= job.workers_needed:
            messages.error(request, _("All positions for this job have been filled."))
        else:
            application.status = JobApplication.Status.SELECTED
            application.save(update_fields=["status"])
            if selected + 1 >= job.workers_needed:
                job.status = Job.Status.FILLED
                job.save(update_fields=["status"])
                remaining = JobApplication.objects.filter(
                    job=job, status=JobApplication.Status.APPLIED
                ).exclude(pk=application.pk)
                for applicant in UserModel.objects.filter(job_applications__in=remaining).distinct():
                    notify(applicant, lambda: f"The positions for {job.title} have been filled.")
                remaining.update(status=JobApplication.Status.DECLINED)
            notify(application.worker, lambda: f"You were selected for {job.title}.")
            messages.success(request, _("Worker selected. Their phone is now visible in your dashboard."))
    return redirect("role_dashboard", role="farmer")


@role_required(User.Role.VEHICLE)
@require_http_methods(["GET", "POST"])
def vehicle_create(request):
    blocked = require_listing_documents(request)
    if blocked:
        return blocked
    form = VehicleForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        vehicle = form.save(commit=False)
        vehicle.owner = request.user
        vehicle.status = Vehicle.Status.PENDING
        vehicle.active = False
        vehicle.save()
        notify_super_admins(
            lambda: _("A vehicle listing is waiting for Super Admin review.")
        )
        notify(
            request.user,
            lambda: _("Your vehicle listing was submitted for Super Admin review."),
            "/dashboard/",
        )
        messages.success(request, _("Vehicle listing is awaiting administrator approval."))
        return redirect("role_dashboard", role="vehicle")
    return render(request, "market/form_page.html", {
        "form": form,
        "title": _("Add a vehicle"),
        "media_upload_mode": "vehicle",
        "generic_signature_url": reverse("cloudinary_signature"),
    })


def vehicle_board(request):
    vehicles = filter_document_eligible(Vehicle.objects.filter(
        active=True,
        status=Vehicle.Status.APPROVED,
        owner__account_status=User.AccountStatus.APPROVED,
        insurance_expiry__gte=timezone.localdate(),
        puc_expiry__gte=timezone.localdate(),
    ).select_related("owner"), "owner")
    district = request.GET.get("district", "").strip()[:80]
    if district:
        vehicles = vehicles.filter(district__icontains=district)
    issues = (
        document_gate_for(request.user)
        if request.user.is_authenticated and request.user.role == User.Role.VEHICLE
        else []
    )
    return render(
        request,
        "market/vehicle_board.html",
        {"vehicles": vehicles, "document_gate": issues, "can_create_listings": not issues},
    )


def bulk_board(request):
    requirements = BulkRequirement.objects.filter(
        status=BulkRequirement.Status.OPEN,
        closes_on__gte=timezone.localdate(),
    ).select_related("company")
    district = request.GET.get("district", "").strip()[:80]
    if district:
        requirements = requirements.filter(district__icontains=district)
    return render(request, "market/bulk_board.html", {"requirements": requirements, "district": district})


@role_required(User.Role.COMPANY)
@require_http_methods(["GET", "POST"])
def bulk_create(request):
    form = BulkRequirementForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        requirement = form.save(commit=False)
        requirement.company = request.user
        requirement.save()
        messages.success(request, _("Your bulk requirement is open for farmer offers."))
        return redirect("bulk_board")
    return render(request, "market/form_page.html", {"form": form, "title": _("Post a bulk requirement")})


@role_required(User.Role.FARMER)
@require_POST
def bulk_offer_create(request, requirement_id):
    requirement = get_object_or_404(
        BulkRequirement,
        pk=requirement_id,
        status=BulkRequirement.Status.OPEN,
        closes_on__gte=timezone.localdate(),
    )
    form = FarmerOfferForm(request.POST)
    if form.is_valid():
        offer = form.save(commit=False)
        offer.requirement = requirement
        offer.farmer = request.user
        if offer.quantity > requirement.quantity:
            messages.error(request, _("Your offer cannot exceed the requested quantity."))
        else:
            try:
                offer.save()
            except IntegrityError:
                messages.error(request, _("You have already offered for this requirement."))
            else:
                notify(requirement.company, lambda: f"A farmer made an offer for {requirement.title}.")
                messages.success(request, _("Your offer has been sent to the company."))
    else:
        messages.error(request, _("Enter a valid quantity and price for your offer."))
    return redirect("bulk_board")


@role_required(User.Role.COMPANY)
@require_POST
def bulk_offer_select(request, offer_id):
    try:
        with transaction.atomic():
            offer = get_object_or_404(
                FarmerOffer.objects.select_related("requirement", "farmer"),
                pk=offer_id,
                requirement__company=request.user,
            )
            requirement = BulkRequirement.objects.select_for_update().get(pk=offer.requirement_id)
            offer = FarmerOffer.objects.select_for_update().get(pk=offer.pk)
            if (
                requirement.status != BulkRequirement.Status.OPEN
                or requirement.closes_on < timezone.localdate()
                or offer.status != FarmerOffer.Status.OFFERED
            ):
                raise ValidationError(_("This offer is no longer available."))
            offer.status = FarmerOffer.Status.SELECTED
            offer.save(update_fields=["status"])
            FarmerOffer.objects.filter(requirement=requirement).exclude(pk=offer.pk).update(
                status=FarmerOffer.Status.DECLINED
            )
            requirement.status = BulkRequirement.Status.FULFILLED
            requirement.save(update_fields=["status"])
            total = (offer.quantity * offer.unit_price).quantize(Decimal("0.01"))
            bulk_order = BulkOrder.objects.create(
                offer=offer,
                company=request.user,
                farmer=offer.farmer,
                quantity=offer.quantity,
                total=total,
                status=BulkOrder.Status.ACCEPTED,
            )
            from .models import SellerLedger

            SellerLedger.objects.create(bulk_order=bulk_order, seller=offer.farmer, amount_owed=total)
    except ValidationError as error:
        messages.error(request, str(error))
    else:
        notify(offer.farmer, lambda: f"Your offer for {requirement.title} was accepted.")
        messages.success(request, _("Farmer offer accepted; a bulk order is now recorded."))
    return redirect("role_dashboard", role="company")


@login_required
@require_POST
def bulk_order_status(request, bulk_order_id):
    target = request.POST.get("status")
    with transaction.atomic():
        bulk_order = get_object_or_404(BulkOrder.objects.select_for_update(), pk=bulk_order_id)
        transitions = {
            (bulk_order.farmer_id, BulkOrder.Status.ACCEPTED, BulkOrder.Status.READY),
            (bulk_order.company_id, BulkOrder.Status.READY, BulkOrder.Status.DELIVERED),
        }
        if (request.user.pk, bulk_order.status, target) not in transitions:
            raise PermissionDenied
        bulk_order.status = target
        bulk_order.save(update_fields=["status"])
    other_party = bulk_order.company if request.user == bulk_order.farmer else bulk_order.farmer
    notify(other_party, lambda: f"Bulk order #{bulk_order.pk} status: {bulk_order.get_status_display()}.")
    return redirect("dashboard")


@login_required
@require_POST
def vehicle_request(request, vehicle_id):
    if request.user.role != User.Role.FARMER:
        raise PermissionDenied
    vehicle = get_object_or_404(
        filter_document_eligible(Vehicle.objects.filter(
            status=Vehicle.Status.APPROVED,
            active=True,
            insurance_expiry__gte=timezone.localdate(),
            puc_expiry__gte=timezone.localdate(),
            owner__account_status=User.AccountStatus.APPROVED,
        ), "owner"),
        pk=vehicle_id,
    )
    if vehicle.owner_id == request.user.pk:
        raise PermissionDenied
    try:
        pickup_at = timezone.datetime.fromisoformat(request.POST.get("pickup_at", ""))
        if timezone.is_naive(pickup_at):
            pickup_at = timezone.make_aware(pickup_at)
        distance = VehicleBooking._meta.get_field("distance_km").clean(
            Decimal(request.POST.get("distance_km", "0")), None
        )
        duration_hours = VehicleBooking._meta.get_field("duration_hours").clean(
            Decimal(request.POST.get("duration_hours", "0")), None
        )
        pickup_district = request.POST.get("pickup_district", "").strip()[:80]
        destination = request.POST.get("destination", "").strip()[:180]
        if (
            distance <= 0
            or duration_hours <= 0
            or pickup_at <= timezone.now()
            or not pickup_district
            or not destination
        ):
            raise ValueError
        total = VehicleBooking._meta.get_field("estimated_total").clean(
            (distance * vehicle.rate_per_km).quantize(Decimal("0.01")),
            None,
        )
    except (ValueError, InvalidOperation, ValidationError):
        messages.error(request, _("Enter a valid pickup time and distance."))
        return redirect("vehicle_board")
    VehicleBooking.objects.create(
        vehicle=vehicle,
        requester=request.user,
        pickup_at=pickup_at,
        duration_hours=duration_hours,
        pickup_district=pickup_district,
        destination=destination,
        distance_km=distance,
        estimated_total=total,
    )
    notify(vehicle.owner, lambda: f"A vehicle booking was requested for {pickup_at:%d/%m/%Y %H:%M}.")
    messages.success(request, _("Booking request sent. Your phone will be shared after approval."))
    return redirect("dashboard")


@role_required(User.Role.VEHICLE)
@require_POST
def vehicle_booking_update(request, booking_id):
    booking = get_object_or_404(
        VehicleBooking.objects.select_related("vehicle"),
        pk=booking_id,
        vehicle__owner=request.user,
    )
    action = request.POST.get("action")
    try:
        if action == "approve":
            approve_vehicle_booking(booking)
        elif action == "complete" and booking.status == VehicleBooking.Status.APPROVED:
            booking.status = VehicleBooking.Status.COMPLETED
            booking.save(update_fields=["status"])
        else:
            raise ValidationError(_("This booking action is not available."))
    except ValidationError as error:
        messages.error(request, str(error))
    else:
        notify(
            booking.requester,
            lambda: f"Your vehicle booking was {booking.get_status_display()}.",
        )
        messages.success(
            request,
            _("Booking %(status)s.") % {"status": booking.get_status_display()},
        )
    return redirect("role_dashboard", role="vehicle")


@role_required(User.Role.DELIVERY)
@require_POST
def delivery_toggle(request):
    available = request.POST.get("available") == "true"
    if available and not _delivery_licence_is_current(request.user):
        messages.error(request, _("Upload a current driving licence and wait for Super Admin approval before going available."))
        return redirect("account_documents")
    request.user.is_available = available
    request.user.save(update_fields=["is_available"])
    return redirect("role_dashboard", role="delivery")


def _delivery_licence_is_current(user):
    document = user.verification_documents.filter(
        kind=VerificationDocument.Kind.DRIVING_LICENCE,
        status=VerificationDocument.Status.VERIFIED,
    ).order_by("-submitted_at").first()
    return bool(
        document
        and document.expires_on
        and document.expires_on >= timezone.localdate()
    )


@role_required(User.Role.DELIVERY)
@require_POST
def delivery_accept(request, task_id):
    if not _delivery_licence_is_current(request.user):
        messages.error(request, _("A current Super Admin-approved driving licence is required to accept delivery tasks."))
        return redirect("account_documents")
    if not request.user.is_available:
        messages.error(request, _("Set your delivery availability to available before accepting a task."))
        return redirect("role_dashboard", role="delivery")
    if not request.user.service_area:
        raise PermissionDenied
    available_districts = [
        district.strip()
        for district in request.user.service_area.split(",")
        if district.strip()
    ]
    area_filter = Q(pk__in=[])
    for district in available_districts:
        area_filter |= Q(order__listing__district__iexact=district)
    try:
        candidate = get_object_or_404(
            DeliveryTask.objects.select_related("order__listing"),
            pk=task_id,
            status=DeliveryTask.Status.OPEN,
            expires_at__gt=timezone.now(),
        )
    except OperationalError as error:
        if connection.vendor != "sqlite" or "locked" not in str(error).casefold():
            raise
        logger.warning("SQLite was busy reading delivery task %s", task_id)
        messages.error(request, _("The database is busy. Please retry accepting this task."))
        return redirect("role_dashboard", role="delivery")
    if not user_serves_district(request.user, candidate.order.listing_district):
        raise PermissionDenied
    active_tasks = DeliveryTask.objects.filter(
        partner=request.user,
        status__in=[DeliveryTask.Status.ACCEPTED, DeliveryTask.Status.PICKED_UP],
    )
    try:
        with transaction.atomic():
            task = DeliveryTask.objects.filter(
                pk=task_id,
                status=DeliveryTask.Status.OPEN,
                partner__isnull=True,
                expires_at__gt=timezone.now(),
            ).filter(area_filter).filter(~Exists(active_tasks)).update(
                partner=request.user,
                status=DeliveryTask.Status.ACCEPTED,
            )
            if task != 1:
                messages.error(
                    request,
                    _("Another partner accepted this task, or you already have an active delivery."),
                )
                return redirect("role_dashboard", role="delivery")
            delivery_task = get_object_or_404(
                DeliveryTask.objects.select_related("order"),
                pk=task_id,
            )
            delivery_task.order.status = Order.Status.OUT_FOR_DELIVERY
            delivery_task.order.save(update_fields=["status"])
            notify(delivery_task.order.buyer, N_("A delivery partner accepted your order."))
    except IntegrityError:
        messages.error(request, _("You already have an active delivery or another partner accepted this task."))
        return redirect("role_dashboard", role="delivery")
    except OperationalError as error:
        if connection.vendor != "sqlite" or "locked" not in str(error).casefold():
            raise
        logger.warning("SQLite was busy during delivery acceptance for task %s", task_id)
        messages.error(request, _("The database is busy. Please retry accepting this task."))
        return redirect("role_dashboard", role="delivery")
    messages.success(request, _("Delivery task accepted."))
    return redirect("role_dashboard", role="delivery")


@role_required(User.Role.DELIVERY)
@require_POST
def delivery_update(request, task_id):
    task = get_object_or_404(DeliveryTask.objects.select_related("order"), pk=task_id, partner=request.user)
    target = request.POST.get("status")
    transitions = {
        (DeliveryTask.Status.ACCEPTED, DeliveryTask.Status.PICKED_UP),
        (DeliveryTask.Status.PICKED_UP, DeliveryTask.Status.DELIVERED),
    }
    if (task.status, target) not in transitions:
        raise PermissionDenied
    task.status = target
    task.save(update_fields=["status"])
    if target == DeliveryTask.Status.DELIVERED:
        task.order.status = Order.Status.DELIVERED
        task.order.save(update_fields=["status"])
        notify(task.order.buyer, N_("Your order has been delivered."))
        notify(task.order.seller, N_("Your order has been delivered."))
    return redirect("role_dashboard", role="delivery")


@login_required
@require_POST
def review_create(request, order_id):
    order = get_object_or_404(Order, pk=order_id, buyer=request.user, status=Order.Status.DELIVERED)
    form = ReviewForm(request.POST)
    if form.is_valid():
        review, created = Review.objects.get_or_create(
            order=order,
            defaults={
                "reviewer": request.user,
                "rating": form.cleaned_data["rating"],
                "comment": form.cleaned_data["comment"],
            },
        )
        if not created:
            messages.error(request, _("A review has already been submitted for this order."))
        else:
            notify(order.seller, lambda: f"You received a {review.rating}-star review.")
            messages.success(request, _("Thank you for reviewing your order."))
    else:
        messages.error(request, _("Choose a rating from 1 to 5."))
    return redirect("dashboard")


@login_required
def notification_list(request):
    notifications = request.user.notifications.all()
    if request.method == "POST":
        notifications.filter(read_at__isnull=True).update(read_at=timezone.now())
        return redirect("notifications")
    return render(request, "market/notifications.html", {"notifications": notifications})


@login_required
@require_POST
def payment_verify(request, payment_id):
    payment = get_object_or_404(Payment.objects.select_related("order"), pk=payment_id, order__buyer=request.user)
    try:
        verify_razorpay_payment(
            payment,
            request.POST.get("razorpay_order_id", ""),
            request.POST.get("razorpay_payment_id", ""),
            request.POST.get("razorpay_signature", ""),
        )
    except (ServiceError, ValidationError, razorpay.errors.SignatureVerificationError) as error:
        if payment.status != Payment.Status.PAID:
            payment.status = Payment.Status.FAILED
            payment.save(update_fields=["status", "updated_at"])
        messages.error(request, str(error))
    else:
        messages.success(request, _("Payment verified successfully."))
    return redirect("dashboard")


@login_required
@require_POST
def lab_payment_verify(request, payment_id):
    payment = get_object_or_404(
        LabPayment.objects.select_related("booking"),
        pk=payment_id,
        booking__farmer=request.user,
    )
    try:
        verify_lab_razorpay_payment(
            payment,
            request.POST.get("razorpay_order_id", ""),
            request.POST.get("razorpay_payment_id", ""),
            request.POST.get("razorpay_signature", ""),
        )
    except (ServiceError, ValidationError, razorpay.errors.SignatureVerificationError) as error:
        if payment.status != Payment.Status.PAID:
            payment.status = Payment.Status.FAILED
            payment.save(update_fields=["status", "updated_at"])
            payment.booking.payment_status = Payment.Status.FAILED
            payment.booking.save(update_fields=["payment_status", "updated_at"])
        messages.error(request, str(error))
    else:
        notify(
            payment.booking.lab.user,
            lambda: f"Payment received for laboratory booking #{payment.booking_id}.",
        )
        messages.success(request, _("Laboratory payment verified."))
    return redirect("dashboard")


@login_required
@require_GET
def lab_registration_document_download(request, lab_id):
    lab = get_object_or_404(LabProfile.objects.select_related("user"), pk=lab_id)
    permitted = (
        request.user.pk == lab.user_id
        or is_super_admin(request.user)
        or (
            request.user.role == User.Role.AREA_ADMIN
            and object_matches_area(request.user, lab.user.district, lab.user.pincode)
        )
    )
    if not permitted:
        raise PermissionDenied
    return _private_cloudinary_download(
        lab.registration_document_id,
        lab.registration_document_format,
        "raw" if lab.registration_document_format == "pdf" else "image",
    )


@csrf_exempt
@require_POST
def razorpay_webhook(request):
    signature = request.headers.get("X-Razorpay-Signature", "")
    if not verify_webhook_signature(request.body, signature):
        return HttpResponseBadRequest("Invalid webhook signature")
    try:
        payload = json.loads(request.body)
        payload["event_id"] = request.headers.get("X-Razorpay-Event-Id") or payload.get(
            "event_id"
        ) or __import__("hashlib").sha256(request.body).hexdigest()
        process_razorpay_webhook(payload)
    except (json.JSONDecodeError, ValidationError, IntegrityError):
        logger.exception("Invalid Razorpay webhook payload")
        return HttpResponseBadRequest("Invalid webhook payload")
    return HttpResponse(status=200)


@login_required
@require_POST
def cloudinary_signature(request):
    if (
        request.user.role not in MEDIA_UPLOAD_ROLES
        or request.user.account_status != User.AccountStatus.APPROVED
    ):
        raise PermissionDenied
    try:
        signature = create_upload_signature(request.user)
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)
    return JsonResponse(signature)


@login_required
@require_POST
def listing_media_upload_signature(request):
    listing_id = request.POST.get("listing_id", "").strip()
    if request.user.role in SELLER_ROLES:
        if request.user.account_status != User.AccountStatus.APPROVED:
            return JsonResponse({"error": str(_("Your approved account cannot upload listing media."))}, status=403)
        if not has_required_documents(request.user):
            return JsonResponse(
                {
                    "error": str(
                        _(
                            "Required documents must be approved and current before "
                            "uploading listing media."
                        )
                    )
                },
                status=403,
            )
        if listing_id:
            try:
                listing = Listing.objects.select_related("seller").get(
                    pk=int(listing_id), seller=request.user
                )
            except (ValueError, Listing.DoesNotExist):
                return JsonResponse({"error": str(_("This listing does not belong to your account."))}, status=404)
            if listing.pending_changes:
                return JsonResponse({"error": str(_("Changes are already pending Super Admin approval."))}, status=409)
        else:
            listing = None
        media_owner = request.user if listing is None else listing.seller
    elif request.user.role in {User.Role.AREA_ADMIN, User.Role.ADMIN}:
        if not listing_id:
            return JsonResponse({"error": str(_("Choose a listing before uploading media."))}, status=400)
        try:
            listing = admin_editable_listing(request.user, int(listing_id))
        except ValueError:
            return JsonResponse({"error": str(_("This listing is not available for editing."))}, status=404)
        if (
            listing.seller.account_status != User.AccountStatus.APPROVED
            or not has_required_documents(listing.seller)
        ):
            return JsonResponse({"error": str(_("The listing owner must have current approved documents."))}, status=403)
        if listing.pending_changes:
            return JsonResponse({"error": str(_("Changes are already pending Super Admin approval."))}, status=409)
        media_owner = listing.seller
    else:
        return JsonResponse({"error": str(_("Your approved account cannot upload listing media."))}, status=403)
    kind = request.POST.get("kind", "")
    try:
        signature = create_listing_media_signature(
            media_owner,
            kind,
            listing.pk if listing_id else None,
        )
    except (ServiceError, ValidationError) as error:
        message = "; ".join(error.messages) if isinstance(error, ValidationError) else str(error)
        return JsonResponse({"error": message}, status=503 if isinstance(error, ServiceError) else 400)
    return JsonResponse(signature)


@require_GET
def health(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
        executor = MigrationExecutor(connection)
        pending = executor.migration_plan(executor.loader.graph.leaf_nodes())
    except DatabaseError:
        response = JsonResponse({"status": "unavailable"}, status=503)
    else:
        is_super_admin = (
            request.user.is_authenticated
            and request.user.is_superuser
            and request.user.role == User.Role.ADMIN
        )
        if is_super_admin:
            response = JsonResponse(
                {
                    "status": "migration_required" if pending else "ok",
                    "database": "ok",
                    "pending_migrations": [
                        {"app": migration.app_label, "name": migration.name}
                        for migration, _backwards in pending
                    ],
                },
                status=503 if pending else 200,
            )
        elif pending:
            response = JsonResponse({"status": "unavailable"}, status=503)
        else:
            response = JsonResponse({"status": "ok", "database": "ok"})
    response["Cache-Control"] = "no-store"
    return response


@require_GET
def robots_txt(request):
    content = (
        "User-agent: *\n"
        "Allow: /\n"
        "Disallow: /admin/\n"
        "Disallow: /area-admin/\n"
        "Disallow: /super-admin/\n"
        "Disallow: /dashboard/\n"
        "Disallow: /account/\n"
        "Disallow: /profile/\n"
        "Disallow: /documents/\n"
        "Disallow: /payout/\n"
        "Disallow: /payments/\n"
        "Disallow: /security/\n"
        f"Sitemap: {settings.SITE_URL}/sitemap.xml\n"
    )
    response = HttpResponse(content, content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "public, max-age=3600"
    return response


@require_GET
def google_site_verification(request):
    return HttpResponse(
        "google-site-verification: googlecba984f0cdc3e19e.html",
        content_type="text/html; charset=utf-8",
    )


@require_GET
def sitemap_xml(request):
    namespace = "http://www.sitemaps.org/schemas/sitemap/0.9"
    root = ElementTree.Element(f"{{{namespace}}}urlset")
    for route_name in INDEXABLE_URL_NAMES:
        url_element = ElementTree.SubElement(root, f"{{{namespace}}}url")
        location = ElementTree.SubElement(url_element, f"{{{namespace}}}loc")
        location.text = f"{settings.SITE_URL}{reverse(route_name)}"
    content = ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)
    response = HttpResponse(content, content_type="application/xml; charset=utf-8")
    response["Cache-Control"] = "public, max-age=3600"
    return response


@require_GET
def favicon(request):
    return redirect(staticfiles_storage.url("market/favicon.svg"))


def not_found(request, exception):
    return render(request, "404.html", status=404)


def permission_denied(request, exception):
    return render(request, "403.html", status=403)


def server_error(request):
    return render(request, "500.html", status=500)
