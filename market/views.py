import json
import hashlib
import logging
import secrets
from smtplib import SMTPException
from datetime import timedelta
from decimal import Decimal, InvalidOperation
from functools import wraps

import razorpay
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, get_user_model, login, logout
from django.contrib.auth.decorators import login_required
from django.contrib.admin.views.decorators import staff_member_required
from django.contrib.auth.password_validation import validate_password
from django.contrib.staticfiles.storage import staticfiles_storage
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F, Q, Sum
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .forms import (
    AdminInvitationForm,
    AdminReassignmentForm,
    AreaScopeForm,
    BulkRequirementForm,
    ComplaintActionForm,
    ComplaintForm,
    DriverTripRequestForm,
    ForgotPasswordForm,
    FarmerOfferForm,
    JobForm,
    LabBookingForm,
    LabReportForm,
    LabTestForm,
    PasswordSetForm,
    ListingForm,
    LoginForm,
    ProfileForm,
    RegistrationForm,
    ReviewForm,
    VehicleForm,
    VerificationDocumentForm,
)
from .models import (
    AdminAuditLog,
    AdminInvitation,
    AreaAdminAssignment,
    BulkOrder,
    BulkRequirement,
    Complaint,
    DeliveryTask,
    DriverProfile,
    DriverTrip,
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
    OTPChallenge,
    Payment,
    Review,
    ServiceArea,
    SellerLedger,
    User,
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
    create_document_upload_signature,
    issue_otp,
    notify,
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
    verify_lab_razorpay_payment,
    transition_driver_trip,
)
from .permissions import (
    area_admin_scopes,
    area_scope_query,
    is_super_admin,
    object_matches_area,
    record_admin_action,
    require_super_admin,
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
    User.Role.AREA_ADMIN: "area-admin",
    User.Role.ADMIN: "admin",
}
SELLER_ROLES = {
    User.Role.FARMER,
    User.Role.SHOPKEEPER,
    User.Role.PHARMA,
    User.Role.COMPANY,
}


def client_ip(request):
    return request.META.get("REMOTE_ADDR")


def role_required(*roles):
    def decorate(view):
        @wraps(view)
        @login_required
        def guarded(request, *args, **kwargs):
            if request.user.role not in roles and not request.user.is_superuser:
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return guarded

    return decorate


def home(request):
    listings = (
        Listing.objects.filter(active=True, quantity__gt=0)
        .exclude(seller__role=User.Role.PHARMA, seller__licence_verified=False)
        .select_related("seller")[:6]
    )
    return render(request, "market/home.html", {"listings": listings})


def information_page(request, page):
    pages = {
        "about": ("About InnovateFarmEasy360", "A trusted digital marketplace connecting India's farming communities."),
        "privacy": ("Privacy policy", "We use account and transaction data only to operate and protect InnovateFarmEasy360."),
        "terms": ("Terms of service", "Use accurate listings, honour accepted orders, and follow applicable Indian laws."),
        "refunds": ("Refund policy", "Refunds are reviewed against payment status and the order's recorded outcome."),
    }
    title, body = pages[page]
    return render(request, "market/information.html", {"title": title, "body": body})


@require_http_methods(["GET", "POST"])
def contact(request):
    if request.method == "POST":
        name = request.POST.get("name", "").strip()[:120]
        email = request.POST.get("email", "").strip()[:254]
        message = request.POST.get("message", "").strip()
        if not name or not email or not message or len(message) > 4000:
            messages.error(request, "Please provide your name, email and a message under 4,000 characters.")
        elif not settings.EMAIL_HOST_USER:
            messages.error(request, "Contact email is not configured yet. Please try again later.")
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
                messages.error(request, "We could not deliver your message. Please try again later.")
            else:
                messages.success(request, "Your message has been sent.")
                return redirect("contact")
    return render(request, "market/contact.html")


def register(request, role):
    valid_roles = {
        User.Role.FARMER, User.Role.SHOPKEEPER, User.Role.PHARMA, User.Role.COMPANY,
        User.Role.WORKER, User.Role.DELIVERY, User.Role.VEHICLE, User.Role.DRIVER,
        User.Role.LAB_OWNER,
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
                issue_otp(user.email, OTPChallenge.Purpose.VERIFY, client_ip(request))
            except IntegrityError:
                messages.error(request, "An account already uses this email.")
            except ServiceError as error:
                if "user" in locals():
                    request.session["pending_verify_email"] = user.email
                    messages.error(
                        request,
                        f"{error} You can request another code from the verification page.",
                    )
                    return redirect("verify_otp")
                messages.error(request, "We could not start email verification. Please try again.")
            else:
                request.session.pop("registration_upload_nonce", None)
                request.session["pending_verify_email"] = user.email
                messages.success(request, "Check your email for the six-digit activation code.")
                return redirect("verify_otp")
    return render(
        request,
        "market/register.html",
        {"form": form, "role": role, "upload_nonce": upload_nonce},
    )


@require_POST
def registration_upload_signature(request):
    if request.POST.get("role") not in {User.Role.DRIVER, User.Role.LAB_OWNER}:
        raise PermissionDenied
    nonce = request.session.get("registration_upload_nonce")
    if not nonce:
        raise PermissionDenied
    try:
        signature = create_registration_upload_signature(nonce)
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)
    return JsonResponse(signature)


@require_http_methods(["GET", "POST"])
def verify_otp_view(request):
    email = request.session.get("pending_verify_email")
    if not email:
        return redirect("register_roles")
    if request.method == "POST":
        code = request.POST.get("code", "").strip()
        if not (len(code) == 6 and code.isdigit()):
            messages.error(request, "Enter the six-digit code.")
        elif verify_otp(email, OTPChallenge.Purpose.VERIFY, code):
            user = get_object_or_404(UserModel, email__iexact=email)
            user.email_verified = True
            user.is_active = True
            user.save(update_fields=["email_verified", "is_active"])
            del request.session["pending_verify_email"]
            login(request, user, backend="market.auth.EmailBackend")
            return redirect("dashboard")
        else:
            status = otp_failure_status(email, OTPChallenge.Purpose.VERIFY)
            if status == "expired":
                messages.error(request, "That code has expired or was already used. Request a new code.")
            elif status == "locked":
                messages.error(request, "Too many incorrect codes. Request a new code to continue.")
            else:
                messages.error(request, "That code is incorrect. Check it and try again.")
    return render(request, "market/verify_otp.html", {"email": email})


@require_POST
def resend_otp(request):
    email = request.session.get("pending_verify_email")
    if not email:
        return redirect("register_roles")
    try:
        issue_otp(email, OTPChallenge.Purpose.VERIFY, client_ip(request))
    except ServiceError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, "A new code has been emailed.")
    return redirect("verify_otp")


@require_http_methods(["GET", "POST"])
def login_view(request):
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
            messages.error(request, "Too many failed sign-in attempts. Try again later.")
        else:
            user = authenticate(request, email=email, password=form.cleaned_data["password"])
            LoginAttempt.objects.create(email=email, ip_address=client_ip(request), successful=bool(user))
            if user:
                login(request, user)
                return redirect("dashboard")
            messages.error(request, "Email or password is incorrect, or the account is not verified.")
    return render(request, "market/login.html", {"form": form})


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
                messages.success(request, "If the account exists, a reset code has been sent.")
        else:
            messages.success(request, "If the account exists, a reset code has been sent.")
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
            messages.success(request, "If the account exists, a new reset code has been sent.")
    else:
        messages.success(request, "If the account exists, a new reset code has been sent.")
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
            messages.error(request, "Use a password with at least 10 characters.")
        elif password != confirm:
            messages.error(request, "Passwords do not match.")
        else:
            try:
                validate_password(password, user)
            except ValidationError as error:
                messages.error(request, " ".join(error.messages))
            else:
                if not (len(code) == 6 and code.isdigit()):
                    messages.error(request, "Enter the six-digit code from your email.")
                elif not user or not verify_otp(email, OTPChallenge.Purpose.RESET, code):
                    status = otp_failure_status(email, OTPChallenge.Purpose.RESET)
                    if status == "expired":
                        messages.error(request, "That code has expired or was already used. Request a new code.")
                    elif status == "locked":
                        messages.error(request, "Too many incorrect codes. Request a new code to continue.")
                    else:
                        messages.error(request, "That code is incorrect. Check it and try again.")
                else:
                    user.set_password(password)
                    user.save(update_fields=["password"])
                    del request.session["reset_email"]
                    messages.success(request, "Your password was reset. Sign in with the new password.")
                    return redirect("login")
    return render(
        request,
        "market/reset_password.html",
        {"email": email, "code": request.POST.get("code", "")},
    )


def register_roles(request):
    roles = [
        (key, label)
        for key, label in User.Role.choices
        if key not in {User.Role.ADMIN, User.Role.AREA_ADMIN}
    ]
    return render(request, "market/register_roles.html", {"roles": roles})


@login_required
def dashboard(request):
    if request.user.role == User.Role.AREA_ADMIN:
        return redirect("area_admin_dashboard")
    return redirect("role_dashboard", role=ROLE_ROUTES.get(request.user.role, "farmer"))


@login_required
def role_dashboard(request, role):
    if request.user.role == User.Role.AREA_ADMIN:
        return redirect("area_admin_dashboard")
    if role not in {ROLE_ROUTES.get(request.user.role), request.user.role} and not request.user.is_superuser:
        raise PermissionDenied
    user = request.user
    context = {
        "orders": Order.objects.filter(Q(buyer=user) | Q(seller=user)).select_related(
            "listing", "buyer", "seller"
        )[:8],
        "listings": Listing.objects.filter(seller=user)[:6],
        "jobs": Job.objects.filter(farmer=user).prefetch_related("applications")[:6],
        "applications": JobApplication.objects.filter(worker=user).select_related("job")[:6],
        "vehicles": Vehicle.objects.filter(owner=user)[:6],
        "bookings": VehicleBooking.objects.filter(Q(requester=user) | Q(vehicle__owner=user))
        .select_related("vehicle", "requester")[:6],
        "tasks": DeliveryTask.objects.filter(Q(partner=user) | Q(status=DeliveryTask.Status.OPEN))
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
    return render(request, "market/dashboard.html", context)


def driver_board(request):
    drivers = DriverProfile.objects.filter(
        approved=True,
        is_available=True,
        licence_expiry__gte=timezone.localdate(),
        user__is_active=True,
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
            form.add_error("pickup_at", "Choose a future pickup time.")
        elif trip.pickup_district.casefold() not in {
            district.strip().casefold() for district in driver.service_districts.split(",")
        }:
            form.add_error("pickup_district", "This driver does not serve the selected district.")
        else:
            trip.save()
            notify(driver.user, f"New trip request from {request.user.get_full_name() or request.user.email}.")
            messages.success(request, "Trip request sent to the driver.")
            return redirect("dashboard")
    return render(request, "market/form_page.html", {"form": form, "title": f"Request {driver.user.get_full_name() or 'driver'}"})


@role_required(User.Role.DRIVER)
@require_POST
def driver_trip_action(request, trip_id):
    trip = get_object_or_404(DriverTrip, pk=trip_id, driver__user=request.user)
    action = request.POST.get("action", "")
    try:
        updated = transition_driver_trip(trip, action, request.user)
    except ValidationError as error:
        messages.error(request, "; ".join(error.messages))
    else:
        notify(updated.requester, f"Driver trip request status: {updated.get_status_display()}.")
        messages.success(request, f"Trip marked {updated.get_status_display().lower()}.")
    return redirect("dashboard")


@role_required(User.Role.DRIVER)
@require_POST
def driver_availability(request):
    profile = get_object_or_404(DriverProfile, user=request.user)
    profile.is_available = request.POST.get("available") == "true"
    profile.save(update_fields=["is_available"])
    messages.success(request, "Driver availability updated.")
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
    labs = LabProfile.objects.filter(approved=True, user__is_active=True).select_related("user")
    district = request.GET.get("district", "").strip()[:80]
    category = request.GET.get("category", "")
    if district:
        labs = labs.filter(service_areas__icontains=district)
    tests = LabTest.objects.filter(lab__in=LabProfile.objects.filter(approved=True), active=True)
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
    lab = get_object_or_404(LabProfile, user=request.user, approved=True)
    form = LabTestForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        test = form.save(commit=False)
        test.lab = lab
        test.save()
        messages.success(request, "Laboratory test and price added.")
        return redirect("dashboard")
    return render(request, "market/form_page.html", {"form": form, "title": "Add a laboratory test"})


@role_required(User.Role.FARMER)
@require_http_methods(["GET", "POST"])
def lab_booking_create(request, test_id):
    test = get_object_or_404(
        LabTest.objects.select_related("lab__user"),
        pk=test_id,
        active=True,
        lab__approved=True,
        lab__user__is_active=True,
    )
    form = LabBookingForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        booking = form.save(commit=False)
        booking.farmer = request.user
        booking.lab = test.lab
        booking.test = test
        booking.amount = test.price
        booking.save()
        notify(test.lab.user, f"New laboratory booking for {test.name}.")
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
        messages.success(request, "Laboratory booking requested. Pay cash at the lab.")
        return redirect("dashboard")
    return render(
        request,
        "market/form_page.html",
        {"form": form, "title": f"Book {test.name} · ₹{test.price}"},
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
    if action == "cash_paid":
        if booking.payment_method != LabBooking.PaymentMethod.COD:
            raise PermissionDenied
        booking.payment_status = Payment.Status.PAID
        booking.save(update_fields=["payment_status", "updated_at"])
        notify(booking.farmer, f"Cash payment recorded for laboratory booking #{booking.pk}.")
        messages.success(request, "Cash payment recorded.")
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
    notify(booking.farmer, f"Laboratory booking #{booking.pk}: {booking.get_status_display()}.")
    messages.success(request, "Sample status updated.")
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
        messages.error(request, "Upload a PDF report before submitting.")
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
            raise ValidationError("A report has already been submitted for this booking.")
    except (ServiceError, ValidationError, IntegrityError) as error:
        messages.error(request, str(error))
    else:
        booking.status = LabBooking.Status.REPORT_READY
        booking.sample_status = "Report ready"
        booking.save(update_fields=["status", "sample_status", "updated_at"])
        notify(booking.farmer, f"The report for laboratory booking #{booking.pk} is ready.")
        messages.success(request, "Private report submitted to the farmer.")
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
    notify(booking.lab.user, f"Laboratory booking #{booking.pk} was completed by the farmer.")
    messages.success(request, "Laboratory service marked complete.")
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
        messages.success(request, "Your complaint has been submitted.")
        return redirect("complaint_create")
    complaints = Complaint.objects.filter(submitted_by=request.user)[:10]
    return render(request, "market/complaints.html", {"form": form, "complaints": complaints})


@login_required
def area_admin_dashboard(request):
    scopes = area_admin_scopes(request.user)
    users = UserModel.objects.filter(area_scope_query(scopes)).exclude(
        role__in=[User.Role.ADMIN, User.Role.AREA_ADMIN]
    ).order_by("email")[:40]
    documents = VerificationDocument.objects.filter(
        area_scope_query(scopes, "user__district", "user__pincode")
    ).select_related("user")[:40]
    listings = Listing.objects.filter(area_scope_query(scopes)).select_related("seller")[:40]
    complaints = Complaint.objects.filter(area_scope_query(scopes)).select_related("submitted_by")[:40]
    drivers = DriverProfile.objects.filter(area_scope_query(scopes, "user__district", "user__pincode")).select_related("user")
    labs = LabProfile.objects.filter(area_scope_query(scopes, "user__district", "user__pincode")).select_related("user")
    return render(
        request,
        "market/area_admin_dashboard.html",
        {
            "areas": scopes,
            "users": users,
            "documents": documents,
            "listings": listings,
            "complaints": complaints,
            "drivers": drivers,
            "labs": labs,
            "complaint_status_choices": Complaint.Status.choices,
        },
    )


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_user_action(request, user_id):
    scopes = area_admin_scopes(request.user)
    target = get_object_or_404(UserModel.objects.filter(area_scope_query(scopes)), pk=user_id)
    if target.is_staff or target.role in {User.Role.ADMIN, User.Role.AREA_ADMIN}:
        raise PermissionDenied
    action = request.POST.get("action")
    if action == "verify":
        target.email_verified = True
        target.save(update_fields=["email_verified"])
    elif action == "suspend":
        target.is_active = False
        target.save(update_fields=["is_active"])
    elif action == "activate":
        target.is_active = True
        target.save(update_fields=["is_active"])
    else:
        raise PermissionDenied
    record_admin_action(request.user, f"user_{action}", target, f"Area admin {action}d user {target.email}", request)
    notify(target, f"Your account status was updated by the area administrator.")
    return redirect("area_admin_dashboard")


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_document_action(request, document_id):
    scopes = area_admin_scopes(request.user)
    document = get_object_or_404(
        VerificationDocument.objects.select_related("user").filter(
            area_scope_query(scopes, "user__district", "user__pincode")
        ),
        pk=document_id,
    )
    action = request.POST.get("action")
    if action not in {"verify", "reject"}:
        raise PermissionDenied
    document.status = (
        VerificationDocument.Status.VERIFIED
        if action == "verify"
        else VerificationDocument.Status.REJECTED
    )
    document.reviewer = request.user
    document.reviewed_at = timezone.now()
    document.save(update_fields=["status", "reviewer", "reviewed_at"])
    if document.kind == VerificationDocument.Kind.PHARMACY_LICENCE and document.user.role == User.Role.PHARMA:
        document.user.licence_verified = action == "verify"
        document.user.save(update_fields=["licence_verified"])
    record_admin_action(request.user, f"document_{action}", document, f"Area admin {action}d document #{document.pk}", request)
    notify(document.user, f"Your {document.get_kind_display().lower()} was {action}d.")
    return redirect("area_admin_dashboard")


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_listing_action(request, listing_id):
    scopes = area_admin_scopes(request.user)
    listing = get_object_or_404(Listing.objects.filter(area_scope_query(scopes)), pk=listing_id)
    action = request.POST.get("action")
    if action not in {"verify", "reject"}:
        raise PermissionDenied
    listing.verified = action == "verify"
    listing.active = action == "verify"
    listing.save(update_fields=["verified", "active"])
    record_admin_action(request.user, f"listing_{action}", listing, f"Area admin {action}d listing #{listing.pk}", request)
    notify(listing.seller, f"Your listing '{listing.title}' was {action}d after review.")
    return redirect("area_admin_dashboard")


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_professional_action(request, user_id):
    scopes = area_admin_scopes(request.user)
    target_user = get_object_or_404(UserModel.objects.filter(area_scope_query(scopes)), pk=user_id)
    action = request.POST.get("action")
    if action not in {"approve", "reject"}:
        raise PermissionDenied
    driver = DriverProfile.objects.filter(user=target_user).first()
    lab = LabProfile.objects.filter(user=target_user).first()
    if driver:
        driver.approved = action == "approve"
        driver.save(update_fields=["approved"])
        target = driver
        label = "driver"
    elif lab:
        lab.approved = action == "approve"
        lab.save(update_fields=["approved"])
        target = lab
        label = "laboratory"
    else:
        raise PermissionDenied
    record_admin_action(
        request.user,
        f"{label}_{action}",
        target,
        f"Area admin {action}d {label} profile for {target_user.email}",
        request,
    )
    notify(target_user, f"Your {label} profile was {action}d by an area administrator.")
    messages.success(request, f"{label.title()} profile {action}d.")
    return redirect("area_admin_dashboard")


@role_required(User.Role.AREA_ADMIN)
@require_POST
def area_admin_complaint_action(request, complaint_id):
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
        record_admin_action(request.user, "complaint_updated", complaint, f"Area admin updated complaint #{complaint.pk}", request)
        notify(complaint.submitted_by, f"Your complaint '{complaint.subject}' status is {complaint.get_status_display()}.")
    else:
        messages.error(request, "Enter a valid complaint status and note.")
    return redirect("area_admin_dashboard")


@login_required
@require_POST
def super_admin_complaint_action(request, complaint_id):
    require_super_admin(request.user)
    complaint = get_object_or_404(Complaint, pk=complaint_id)
    status = request.POST.get("status")
    note = request.POST.get("resolution_note", "").strip()
    if status not in Complaint.Status.values or len(note) > 4000:
        messages.error(request, "Choose a valid complaint status and note.")
        return redirect("super_admin_dashboard")
    complaint.status = status
    complaint.resolution_note = note
    complaint.escalated = status == Complaint.Status.ESCALATED
    complaint.assigned_admin = None
    complaint.save(update_fields=["status", "resolution_note", "escalated", "assigned_admin", "updated_at"])
    record_admin_action(request.user, "complaint_managed", complaint, f"Super Admin updated complaint #{complaint.pk}", request)
    notify(complaint.submitted_by, f"Your complaint '{complaint.subject}' status is {complaint.get_status_display()}.")
    return redirect("super_admin_dashboard")


@login_required
def super_admin_dashboard(request):
    require_super_admin(request.user)
    return render(
        request,
        "market/super_admin_dashboard.html",
        {
            "invite_form": AdminInvitationForm(),
            "area_form": AreaScopeForm(),
            "reassignment_form": AdminReassignmentForm(),
            "admins": UserModel.objects.filter(role=User.Role.AREA_ADMIN).prefetch_related("area_assignments__area"),
            "areas": ServiceArea.objects.order_by("district", "pincode"),
            "complaints": Complaint.objects.select_related("submitted_by")[:20],
            "audit_logs": AdminAuditLog.objects.select_related("actor")[:50],
            "complaint_status_choices": Complaint.Status.choices,
            "stats": {
                "users": UserModel.objects.count(),
                "complaints": Complaint.objects.count(),
                "open_complaints": Complaint.objects.exclude(status=Complaint.Status.RESOLVED).count(),
                "payments": Payment.objects.filter(status=Payment.Status.PAID).count()
                + LabPayment.objects.filter(status=Payment.Status.PAID).count(),
            },
        },
    )


@login_required
@require_POST
def super_admin_invite(request):
    require_super_admin(request.user)
    form = AdminInvitationForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Enter a new email and select at least one service area.")
        return redirect("super_admin_dashboard")
    token = secrets.token_urlsafe(40)
    invite = AdminInvitation.objects.create(
        email=form.cleaned_data["email"],
        token_hash=hashlib.sha256(token.encode()).hexdigest(),
        invited_by=request.user,
        expires_at=timezone.now() + timedelta(days=2),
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
        messages.error(request, "Invitation email could not be sent. Check SMTP settings and try again.")
    else:
        record_admin_action(request.user, "area_admin_invited", invite, f"Invited {invite.email} as area administrator", request)
        messages.success(request, f"Invitation sent to {invite.email}.")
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
                    messages.error(request, "An account already uses this email. Contact the Super Admin.")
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
                            AreaAdminAssignment(administrator=administrator, area=area)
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
            messages.error(request, "This invitation could not be accepted. Contact the Super Admin.")
        else:
            if invite.accepted_at:
                messages.success(request, "Invitation accepted. Sign in to your area administrator dashboard.")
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
        messages.success(request, "Service area added.")
    else:
        messages.error(request, "Enter a district or pincode for this area.")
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
        old_areas = list(administrator.area_assignments.select_related("area").values_list("area__district", "area__pincode"))
        with transaction.atomic():
            AreaAdminAssignment.objects.filter(administrator=administrator).delete()
            assignments = [
                AreaAdminAssignment(administrator=administrator, area=area)
                for area in form.cleaned_data["areas"]
            ]
            AreaAdminAssignment.objects.bulk_create(assignments)
            administrator.is_active = form.cleaned_data["active"]
            administrator.save(update_fields=["is_active"])
        record_admin_action(
            request.user,
            "area_admin_reassigned",
            administrator,
            f"Updated area access for {administrator.email}",
            request,
            {"previous_areas": old_areas, "new_areas": [str(area) for area in form.cleaned_data["areas"]], "active": administrator.is_active},
        )
        messages.success(request, f"Area administrator {administrator.email} updated.")
    else:
        messages.error(request, "Choose an area administrator and valid area assignments.")
    return redirect("super_admin_dashboard")


@login_required
def profile(request):
    form = ProfileForm(request.POST if request.method == "POST" else None, instance=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Your profile has been updated.")
        return redirect("profile")
    documents = request.user.verification_documents.select_related("reviewer").all()
    return render(
        request,
        "market/profile.html",
        {"form": form, "documents": documents, "document_form": VerificationDocumentForm()},
    )


@login_required
@require_POST
def document_upload_signature(request):
    try:
        signature = create_document_upload_signature(request.user)
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)
    return JsonResponse(signature)


@login_required
@require_POST
def document_submit(request):
    form = VerificationDocumentForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Upload a supported document before submitting it for review.")
        return redirect("profile")
    try:
        document = validate_verification_asset(
            request.user,
            form.cleaned_data["kind"],
            form.cleaned_data["public_id"],
            form.cleaned_data["resource_type"],
            form.cleaned_data["file_format"],
        )
    except IntegrityError:
        messages.error(request, "This document has already been submitted.")
    except (ServiceError, ValidationError) as error:
        messages.error(request, str(error))
    else:
        messages.success(request, f"{document.get_kind_display()} submitted for administrator review.")
    return redirect("profile")


@login_required
@require_GET
def verification_document_download(request, document_id):
    document = get_object_or_404(VerificationDocument, pk=document_id)
    permitted = (
        document.user_id == request.user.pk
        or is_super_admin(request.user)
        or (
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


def marketplace(request):
    listings = Listing.objects.filter(active=True, quantity__gt=0).select_related("seller")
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
        ("min_price", "price__gte", "minimum"),
        ("max_price", "price__lte", "maximum"),
    ):
        raw_price = request.GET.get(query_key, "").strip()
        if not raw_price:
            continue
        try:
            price = Decimal(raw_price)
        except (InvalidOperation, ValueError):
            messages.error(request, f"Enter a valid {label} price.")
            continue
        if not price.is_finite() or price < 0:
            messages.error(request, f"Enter a valid {label} price.")
            continue
        listings = listings.filter(**{lookup: price})
    listings = listings.exclude(seller__role=User.Role.PHARMA, seller__licence_verified=False)
    return render(
        request,
        "market/marketplace.html",
        {
            "listings": listings,
            "categories": Listing.Category.choices,
            "filters": request.GET,
        },
    )


@role_required(*SELLER_ROLES)
@require_http_methods(["GET", "POST"])
def listing_create(request):
    if request.user.role == User.Role.PHARMA and not request.user.licence_verified:
        messages.error(request, "Your pharmacy licence must be verified before listing products.")
        return redirect("role_dashboard", role=ROLE_ROUTES[request.user.role])
    form = ListingForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        listing = form.save(commit=False)
        listing.seller = request.user
        listing.save()
        messages.success(request, "Your listing is now available in the marketplace.")
        return redirect("marketplace")
    return render(request, "market/form_page.html", {"form": form, "title": "Create a listing"})


@role_required(*SELLER_ROLES)
@require_http_methods(["GET", "POST"])
def listing_edit(request, listing_id):
    listing = get_object_or_404(Listing, pk=listing_id, seller=request.user)
    if request.user.role == User.Role.PHARMA and not request.user.licence_verified:
        raise PermissionDenied
    form = ListingForm(request.POST or None, instance=listing)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Listing and stock updated.")
        return redirect("dashboard")
    return render(request, "market/form_page.html", {"form": form, "title": "Update listing and stock"})


@login_required
@require_POST
def order_create(request, listing_id):
    order = None
    method = request.POST.get("payment_method", Order.PaymentMethod.COD)
    try:
        quantity = Decimal(request.POST.get("quantity", "0"))
        if method not in Order.PaymentMethod.values:
            raise ValidationError("Choose a supported payment method.")
        if method == Order.PaymentMethod.RAZORPAY and (
            not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET
        ):
            raise ServiceError("Razorpay is not configured. Choose cash on delivery or contact the site administrator.")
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
        messages.error(request, str(error))
        return redirect("marketplace")
    messages.success(request, "Order placed. The seller has been notified.")
    return redirect("dashboard")


@login_required
@require_POST
def order_status(request, order_id):
    next_status = request.POST.get("status")
    with transaction.atomic():
        order = get_object_or_404(
            Order.objects.select_for_update().select_related("listing", "buyer", "seller"),
            pk=order_id,
        )
        allowed = {
            (order.seller_id, Order.Status.PLACED, Order.Status.ACCEPTED),
            (order.seller_id, Order.Status.ACCEPTED, Order.Status.READY),
            (order.buyer_id, Order.Status.PLACED, Order.Status.CANCELLED),
        }
        if (request.user.pk, order.status, next_status) not in allowed:
            raise PermissionDenied
        if next_status == Order.Status.CANCELLED:
            if order.payments.filter(status=Payment.Status.PAID).exists():
                messages.error(request, "A paid order cannot be cancelled here; contact support for a refund.")
                return redirect("dashboard")
            order.payments.filter(status=Payment.Status.CREATED).update(status=Payment.Status.FAILED)
            Listing.objects.filter(pk=order.listing_id).update(quantity=F("quantity") + order.quantity)
            SellerLedger.objects.filter(order=order).delete()
        order.status = next_status
        order.save(update_fields=["status"])
        if next_status == Order.Status.READY:
            DeliveryTask.objects.get_or_create(order=order)
    recipient = order.buyer if request.user == order.seller else order.seller
    notify(recipient, f"Order #{order.pk} status: {order.get_status_display()}.")
    messages.success(request, "Order status updated.")
    return redirect("dashboard")


@role_required(User.Role.FARMER)
@require_http_methods(["GET", "POST"])
def job_create(request):
    form = JobForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        job = form.save(commit=False)
        job.farmer = request.user
        job.save()
        messages.success(request, "Your farm job has been posted.")
        return redirect("job_board")
    return render(request, "market/form_page.html", {"form": form, "title": "Post a farm job"})


def job_board(request):
    jobs = Job.objects.filter(status=Job.Status.OPEN).select_related("farmer")
    district = request.GET.get("district", "").strip()[:80]
    if district:
        jobs = jobs.filter(district__icontains=district)
    return render(request, "market/job_board.html", {"jobs": jobs, "district": district})


@role_required(User.Role.WORKER)
@require_POST
def job_apply(request, job_id):
    job = get_object_or_404(Job, pk=job_id, status=Job.Status.OPEN)
    try:
        application, created = JobApplication.objects.get_or_create(
            job=job,
            worker=request.user,
            defaults={"message": request.POST.get("message", "").strip()[:1000]},
        )
    except IntegrityError:
        created = False
    if created:
        notify(job.farmer, f"{request.user.get_full_name()} applied for {job.title}.")
        messages.success(request, "Your application has been sent.")
    else:
        messages.info(request, "You have already applied for this job.")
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
            messages.error(request, "This application cannot be selected.")
        elif selected >= job.workers_needed:
            messages.error(request, "All positions for this job have been filled.")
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
                    notify(applicant, f"The positions for {job.title} have been filled.")
                remaining.update(status=JobApplication.Status.DECLINED)
            notify(application.worker, f"You were selected for {job.title}.")
            messages.success(request, "Worker selected. Their phone is now visible in your dashboard.")
    return redirect("role_dashboard", role="farmer")


@role_required(User.Role.VEHICLE)
@require_http_methods(["GET", "POST"])
def vehicle_create(request):
    form = VehicleForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        vehicle = form.save(commit=False)
        vehicle.owner = request.user
        vehicle.save()
        messages.success(request, "Vehicle added to your fleet.")
        return redirect("role_dashboard", role="vehicle")
    return render(request, "market/form_page.html", {"form": form, "title": "Add a vehicle"})


def vehicle_board(request):
    vehicles = Vehicle.objects.filter(active=True).select_related("owner")
    district = request.GET.get("district", "").strip()[:80]
    if district:
        vehicles = vehicles.filter(district__icontains=district)
    return render(request, "market/vehicle_board.html", {"vehicles": vehicles})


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
        messages.success(request, "Your bulk requirement is open for farmer offers.")
        return redirect("bulk_board")
    return render(request, "market/form_page.html", {"form": form, "title": "Post a bulk requirement"})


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
            messages.error(request, "Your offer cannot exceed the requested quantity.")
        else:
            try:
                offer.save()
            except IntegrityError:
                messages.error(request, "You have already offered for this requirement.")
            else:
                notify(requirement.company, f"A farmer made an offer for {requirement.title}.")
                messages.success(request, "Your offer has been sent to the company.")
    else:
        messages.error(request, "Enter a valid quantity and price for your offer.")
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
                raise ValidationError("This offer is no longer available.")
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
        notify(offer.farmer, f"Your offer for {requirement.title} was accepted.")
        messages.success(request, "Farmer offer accepted; a bulk order is now recorded.")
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
    notify(other_party, f"Bulk order #{bulk_order.pk} status: {bulk_order.get_status_display()}.")
    return redirect("dashboard")


@login_required
@require_POST
def vehicle_request(request, vehicle_id):
    vehicle = get_object_or_404(Vehicle, pk=vehicle_id, active=True)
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
        messages.error(request, "Enter a valid pickup time and distance.")
        return redirect("vehicle_board")
    booking = VehicleBooking.objects.create(
        vehicle=vehicle,
        requester=request.user,
        pickup_at=pickup_at,
        duration_hours=duration_hours,
        pickup_district=pickup_district,
        destination=destination,
        distance_km=distance,
        estimated_total=total,
    )
    notify(vehicle.owner, f"A vehicle booking was requested for {pickup_at:%d %b %Y %H:%M}.")
    messages.success(request, "Booking request sent. Your phone will be shared after approval.")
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
            status_label = "approved"
        elif action == "complete" and booking.status == VehicleBooking.Status.APPROVED:
            booking.status = VehicleBooking.Status.COMPLETED
            booking.save(update_fields=["status"])
            status_label = "completed"
        else:
            raise ValidationError("This booking action is not available.")
    except ValidationError as error:
        messages.error(request, str(error))
    else:
        notify(booking.requester, f"Your vehicle booking was {status_label}.")
        messages.success(request, f"Booking {status_label}.")
    return redirect("role_dashboard", role="vehicle")


@role_required(User.Role.DELIVERY)
@require_POST
def delivery_toggle(request):
    request.user.is_available = request.POST.get("available") == "true"
    request.user.save(update_fields=["is_available"])
    return redirect("role_dashboard", role="delivery")


@role_required(User.Role.DELIVERY)
@require_POST
def delivery_accept(request, task_id):
    if not request.user.is_available:
        messages.error(request, "Set your delivery availability to available before accepting a task.")
        return redirect("role_dashboard", role="delivery")
    with transaction.atomic():
        task = DeliveryTask.objects.filter(
            pk=task_id,
            status=DeliveryTask.Status.OPEN,
            partner__isnull=True,
        ).update(partner=request.user, status=DeliveryTask.Status.ACCEPTED)
        if task != 1:
            messages.error(request, "Another partner accepted this task, or it is no longer available.")
            return redirect("role_dashboard", role="delivery")
        delivery_task = get_object_or_404(DeliveryTask.objects.select_related("order"), pk=task_id)
        delivery_task.order.status = Order.Status.OUT_FOR_DELIVERY
        delivery_task.order.save(update_fields=["status"])
        notify(delivery_task.order.buyer, "A delivery partner accepted your order.")
    messages.success(request, "Delivery task accepted.")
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
        notify(task.order.buyer, "Your order has been delivered.")
        notify(task.order.seller, "Your order has been delivered.")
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
            messages.error(request, "A review has already been submitted for this order.")
        else:
            notify(order.seller, f"You received a {review.rating}-star review.")
            messages.success(request, "Thank you for reviewing your order.")
    else:
        messages.error(request, "Choose a rating from 1 to 5.")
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
        messages.success(request, "Payment verified successfully.")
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
        notify(payment.booking.lab.user, f"Payment received for laboratory booking #{payment.booking_id}.")
        messages.success(request, "Laboratory payment verified.")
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
    if request.user.role not in SELLER_ROLES:
        raise PermissionDenied
    try:
        signature = create_upload_signature()
    except ServiceError as error:
        return JsonResponse({"error": str(error)}, status=503)
    return JsonResponse(signature)


@require_GET
def health(request):
    return JsonResponse({"status": "ok"})


@require_GET
def favicon(request):
    return redirect(staticfiles_storage.url("market/favicon.svg"))


def not_found(request, exception):
    return render(request, "404.html", status=404)


def server_error(request):
    return render(request, "500.html", status=500)


