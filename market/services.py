import hashlib
import hmac
import logging
import re
import secrets
import base64
from collections.abc import Callable
from urllib.parse import urlsplit
from smtplib import SMTPException
from datetime import timedelta
from decimal import Decimal

import cloudinary
import cloudinary.api
import cloudinary.exceptions
import cloudinary.utils
import razorpay
from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import override

from .models import (
    Listing,
    DriverProfile,
    DriverTrip,
    LabPayment,
    Notification,
    Order,
    OrderRefund,
    OTPChallenge,
    Payment,
    PaymentWebhookEvent,
    PayoutDetails,
    SellerLedger,
    User,
    VerificationDocument,
    VehicleBooking,
    Vehicle,
)
from .document_gates import filter_document_eligible, has_required_documents
from .permissions import MARKETPLACE_BUYER_ROLES

logger = logging.getLogger(__name__)
OTP_EXPIRY = timedelta(minutes=10)
OTP_COOLDOWN = timedelta(seconds=60)
OTP_HOURLY_LIMIT = 5


def _localized_notification(message):
    patterns = (
        (r"New order for (?P<listing>.+)\.", _("New order for %(listing)s.")),
        (r"New trip request from (?P<requester>.+)\.", _("New trip request from %(requester)s.")),
        (r"Driver trip request status: (?P<status>.+)\.", _("Driver trip request status: %(status)s.")),
        (r"New laboratory booking for (?P<test>.+)\.", _("New laboratory booking for %(test)s.")),
        (r"Cash payment recorded for laboratory booking #(?P<booking>\d+)\.",
         _("Cash payment recorded for laboratory booking #%(booking)s.")),
        (r"Laboratory booking #(?P<booking>\d+): (?P<status>.+)\.", _("Laboratory booking #%(booking)s: %(status)s.")),
        (r"The report for laboratory booking #(?P<booking>\d+) is ready\.",
         _("The report for laboratory booking #%(booking)s is ready.")),
        (r"Laboratory booking #(?P<booking>\d+) was completed by the farmer\.",
         _("Laboratory booking #%(booking)s was completed by the farmer.")),
        (r"Your account status was updated by the area administrator\.", _(
            "Your account status was updated by the area administrator.")),
        (r"Your (?P<document>.+) was (?P<action>\w+)d\.", _("Your %(document)s was %(action)s.")),
        (r"Your listing '(?P<title>.+)' was (?P<action>\w+)d after review\.",
         _("Your listing '%(title)s' was %(action)s after review.")),
        (r"Your (?P<kind>.+) listing was (?P<action>\w+)d after area review\.",
         _("Your %(kind)s listing was %(action)s after area review.")),
        (r"Your vehicle listing was (?P<action>\w+)d\.", _("Your vehicle listing was %(action)s.")),
        (r"Your (?P<role>.+) profile was (?P<action>\w+)d by an area administrator\.",
         _("Your %(role)s profile was %(action)s by an area administrator.")),
        (r"Your complaint '(?P<subject>.+)' status is (?P<status>.+)\.",
         _("Your complaint '%(subject)s' status is %(status)s.")),
        (r"New (?P<kind>.+) for (?P<listing>.+)\.", _("New %(kind)s for %(listing)s.")),
        (r"Tractor request status: (?P<status>.+)\.", _("Tractor request status: %(status)s.")),
        (r"New equipment (?P<kind>.+) request\.", _("New equipment %(kind)s request.")),
        (r"Equipment order status: (?P<status>.+)\.", _("Equipment order status: %(status)s.")),
        (r"Order #(?P<order>\d+) status: (?P<status>.+)\.", _("Order #%(order)s status: %(status)s.")),
        (r"(?P<applicant>.+) applied for (?P<job>.+)\.", _("%(applicant)s applied for %(job)s.")),
        (r"The positions for (?P<job>.+) have been filled\.", _("The positions for %(job)s have been filled.")),
        (r"You were selected for (?P<job>.+)\.", _("You were selected for %(job)s.")),
        (r"A farmer made an offer for (?P<requirement>.+)\.", _("A farmer made an offer for %(requirement)s.")),
        (r"Your offer for (?P<requirement>.+) was accepted\.", _("Your offer for %(requirement)s was accepted.")),
        (r"Bulk order #(?P<order>\d+) status: (?P<status>.+)\.", _("Bulk order #%(order)s status: %(status)s.")),
        (r"A vehicle booking was requested for (?P<time>.+)\.", _("A vehicle booking was requested for %(time)s.")),
        (r"Your vehicle booking was (?P<status>.+)\.", _("Your vehicle booking was %(status)s.")),
        (r"You received a (?P<rating>\d+)-star review\.", _("You received a %(rating)s-star review.")),
        (r"Payment received for laboratory booking #(?P<booking>\d+)\.",
         _("Payment received for laboratory booking #%(booking)s.")),
    )
    for pattern, template in patterns:
        match = re.fullmatch(pattern, message)
        if match:
            values = match.groupdict()
            if "action" in values:
                values["action"] = {
                    "approve": _("approved"),
                    "verify": _("verified"),
                    "reject": _("rejected"),
                    "suspend": _("suspended"),
                    "activate": _("restored"),
                    "accept": _("accepted"),
                    "complete": _("completed"),
                }.get(values["action"], values["action"])
            return template % values
    if message == "A delivery partner accepted your order.":
        return _("A delivery partner accepted your order.")
    if message == "Your order has been delivered.":
        return _("Your order has been delivered.")
    return _(message)


class ServiceError(Exception):
    pass


def notify(
    user,
    message: str | Callable[[], str],
    url="/dashboard/",
    *,
    include_support_contact=False,
):
    with override(user.preferred_language):
        if callable(message):
            message = message()
        message = _localized_notification(str(message))
        notification = Notification.objects.create(recipient=user, message=message, url=url)
        if settings.EMAIL_HOST_USER:
            try:
                email_message = message
                if include_support_contact:
                    email_message += "\n\n" + _(
                        "For help, email %(email)s: mailto:%(email)s"
                    ) % {"email": settings.SUPPORT_EMAIL}
                send_mail(
                    _("InnovateFarmEasy360 notification"),
                    email_message,
                    settings.DEFAULT_FROM_EMAIL,
                    [user.email],
                    fail_silently=False,
                )
            except (OSError, SMTPException):
                logger.exception("Could not email notification to user %s", user.pk)
        else:
            logger.warning("Email notification skipped because EMAIL_HOST_USER is not configured.")
    return notification


def save_encrypted_payout_details(user, cleaned_data):
    key_material = settings.PAYOUT_ENCRYPTION_KEY or settings.SECRET_KEY
    cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(key_material.encode()).digest()))
    payout, _created = PayoutDetails.objects.get_or_create(user=user)
    if cleaned_data.get("bank_account_number"):
        bank_data = "\n".join(
            [
                cleaned_data["bank_account_name"].strip(),
                cleaned_data["bank_account_number"].strip(),
                cleaned_data["ifsc_code"].strip().upper(),
            ]
        )
        payout.bank_details_encrypted = cipher.encrypt(bank_data.encode()).decode()
        payout.bank_account_mask = f"****{cleaned_data['bank_account_number'][-4:]}"
    if cleaned_data.get("upi_id"):
        upi_id = cleaned_data["upi_id"].strip()
        local, domain = upi_id.split("@", 1)
        payout.upi_id_encrypted = cipher.encrypt(upi_id.encode()).decode()
        payout.upi_id_mask = f"{local[:1]}{'*' * max(len(local) - 1, 2)}@{domain}"
    payout.save()
    return payout


def issue_otp(email, purpose, ip_address):
    now = timezone.now()
    email = email.strip().lower()
    hour_ago = now - timedelta(hours=1)
    sent = OTPChallenge.objects.filter(created_at__gte=hour_ago)
    if sent.filter(email__iexact=email).count() >= OTP_HOURLY_LIMIT:
        raise ServiceError(_("Too many codes requested for this email. Try again later."))
    if ip_address and sent.filter(ip_address=ip_address).count() >= OTP_HOURLY_LIMIT * 3:
        raise ServiceError(_("Too many codes requested from this network. Try again later."))
    recent = (
        OTPChallenge.objects.filter(email__iexact=email, purpose=purpose, created_at__gte=now - OTP_COOLDOWN)
        .order_by("-created_at")
        .first()
    )
    if recent:
        raise ServiceError(_("Please wait 60 seconds before requesting another code."))
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge = OTPChallenge.objects.create(
        email=email,
        purpose=purpose,
        code_hash=make_password(code),
        ip_address=ip_address,
        expires_at=now + OTP_EXPIRY,
    )
    try:
        recipient = User.objects.filter(email__iexact=email).only("preferred_language").first()
        language = recipient.preferred_language if recipient else "en"
        with override(language):
            send_mail(
                _("Your InnovateFarmEasy360 verification code"),
                _("Your verification code is %(code)s. It expires in 10 minutes and can be used once.")
                % {"code": code},
                settings.DEFAULT_FROM_EMAIL,
                [email],
                fail_silently=False,
            )
    except (OSError, SMTPException) as error:
        challenge.delete()
        logger.exception("Could not send OTP email")
        raise ServiceError(_("We could not send the email. Check the email configuration and try again.")) from error
    return challenge


def verify_otp(email, purpose, code):
    now = timezone.now()
    with transaction.atomic():
        challenge = (
            OTPChallenge.objects.select_for_update()
            .filter(
                email__iexact=email.strip(),
                purpose=purpose,
                consumed_at__isnull=True,
                expires_at__gt=now,
                attempts__lt=5,
            )
            .order_by("-created_at")
            .first()
        )
        if not challenge:
            return False
        if not check_password(code, challenge.code_hash):
            challenge.attempts = F("attempts") + 1
            challenge.save(update_fields=["attempts"])
            return False
        challenge.consumed_at = now
        challenge.save(update_fields=["consumed_at"])
        return True


def otp_failure_status(email, purpose):
    challenge = (
        OTPChallenge.objects.filter(email__iexact=email.strip(), purpose=purpose)
        .order_by("-created_at")
        .first()
    )
    if not challenge or challenge.consumed_at or challenge.expires_at <= timezone.now():
        return "expired"
    if challenge.attempts >= 5:
        return "locked"
    return "invalid"


def create_order(*, listing_id, buyer, quantity, payment_method):
    if buyer.role not in MARKETPLACE_BUYER_ROLES:
        raise ValidationError(_("This account role cannot place marketplace orders."))
    quantity = Order._meta.get_field("quantity").clean(quantity, None)
    if quantity <= 0:
        raise ValidationError(_("Quantity must be greater than zero."))
    payment_method = Order._meta.get_field("payment_method").clean(payment_method, None)
    with transaction.atomic():
        eligible_listings = filter_document_eligible(
            Listing.objects.select_for_update().filter(
                pk=listing_id,
                active=True,
                status=Listing.Status.APPROVED,
                seller__account_status=User.AccountStatus.APPROVED,
            ),
            "seller",
        )
        listing = eligible_listings.first()
        if not listing:
            raise ValidationError(_("This listing is no longer available."))
        if buyer.role == User.Role.COMPANY and listing.seller.role != User.Role.FARMER:
            raise ValidationError(_("Companies can place marketplace orders for farmer produce."))
        if listing.seller_id == buyer.pk:
            raise ValidationError(_("You cannot purchase your own listing."))
        if listing.quantity < quantity:
            raise ValidationError(_("There is not enough stock for that quantity."))
        total = Order._meta.get_field("total").clean(
            (listing.price * quantity).quantize(Decimal("0.01")),
            None,
        )
        order = Order.objects.create(
            listing=listing,
            buyer=buyer,
            seller=listing.seller,
            quantity=quantity,
            total=total,
            listing_snapshot={
                "title": listing.title,
                "description": listing.description,
                "category": listing.category,
                "price": str(listing.price),
                "unit": listing.unit,
                "district": listing.district,
                "image_url": listing.image_url,
                "media_type": listing.media_type,
                "media_assets": listing.media_assets or [],
            },
            payment_method=payment_method,
        )
        SellerLedger.objects.create(order=order, seller=listing.seller, amount_owed=total)
        notify(listing.seller, lambda: f"New order for {listing.title}.", "/dashboard/")
        return order


def rollback_unpaid_order(order):
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.status != Order.Status.PLACED or locked.payments.exists():
            return False
        SellerLedger.objects.filter(order=locked).delete()
        locked.delete()
        return True


def initiate_order_refund(refund):
    if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
        raise ServiceError(_("Razorpay refunds are not configured."))
    if refund.gateway_refund_id:
        return refund
    payment = refund.payment
    if not payment.gateway_payment_id:
        raise ServiceError(_("The captured Razorpay payment identifier is missing."))
    client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
    result = client.payment.refund(
        payment.gateway_payment_id,
        {
            "amount": int(refund.amount * 100),
            "receipt": f"order-refund-{payment.order_id}",
            "notes": {"order_id": str(payment.order_id)},
        },
    )
    refund.gateway_refund_id = result["id"]
    refund.status = OrderRefund.Status.PENDING
    refund.save(update_fields=["gateway_refund_id", "status", "updated_at"])
    return refund


def create_razorpay_order(order):
    if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
        raise ServiceError(_("Razorpay is not configured. Choose cash on delivery or contact the site administrator."))
    client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
    amount = int(order.total * 100)
    response = client.order.create(
        {
            "amount": amount,
            "currency": "INR",
            "receipt": f"order-{order.pk}",
            "notes": {"order_id": str(order.pk)},
        }
    )
    payment = Payment.objects.create(
        order=order,
        gateway_order_id=response["id"],
        amount=order.total,
    )
    return payment


def verify_razorpay_payment(payment, razorpay_order_id, razorpay_payment_id, signature):
    if not settings.RAZORPAY_KEY_SECRET:
        raise ServiceError(_("Razorpay payment verification is not configured."))
    if payment.gateway_order_id != razorpay_order_id:
        raise ValidationError(_("The payment does not match this order."))
    client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
    try:
        client.utility.verify_payment_signature(
            {
                "razorpay_order_id": razorpay_order_id,
                "razorpay_payment_id": razorpay_payment_id,
                "razorpay_signature": signature,
            }
        )
    except razorpay.errors.SignatureVerificationError as error:
        raise ValidationError(_("Payment signature verification failed.")) from error
    with transaction.atomic():
        locked = Payment.objects.select_for_update().get(pk=payment.pk)
        if locked.status == Payment.Status.PAID:
            return locked
        locked.gateway_payment_id = razorpay_payment_id
        locked.status = Payment.Status.PAID
        locked.save(update_fields=["gateway_payment_id", "status", "updated_at"])
        return locked


def verify_webhook_signature(body, signature):
    if not settings.RAZORPAY_WEBHOOK_SECRET or not signature:
        return False
    expected = hmac.new(
        settings.RAZORPAY_WEBHOOK_SECRET.encode(),
        body,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


def process_razorpay_webhook(payload):
    event_id = payload.get("event_id") or payload.get("id")
    event_type = payload.get("event")
    event_payload = payload.get("payload", {})
    is_refund_event = (event_type or "").startswith("refund.")
    entity = (
        event_payload.get("refund", {}).get("entity", {})
        if is_refund_event
        else event_payload.get("payment", {}).get("entity", {})
    )
    payment_id = entity.get("payment_id") if is_refund_event else entity.get("id")
    if is_refund_event:
        payment = Payment.objects.filter(gateway_payment_id=payment_id).first()
        lab_payment = LabPayment.objects.filter(gateway_payment_id=payment_id).first()
    else:
        payment = Payment.objects.filter(gateway_order_id=entity.get("order_id")).first()
        lab_payment = LabPayment.objects.filter(gateway_order_id=entity.get("order_id")).first()
    if not event_id or not (payment or lab_payment):
        raise ValidationError(_("Webhook is missing its event or matching payment identifier."))
    if lab_payment and not payment:
        with transaction.atomic():
            lab_payment = LabPayment.objects.select_for_update().select_related("booking").get(pk=lab_payment.pk)
            if PaymentWebhookEvent.objects.filter(event_id=event_id).exists():
                return lab_payment
            lab_payment.event_id = event_id
            if event_type == "payment.captured":
                if entity.get("amount") != int(lab_payment.amount * 100):
                    raise ValidationError(_("Captured amount does not match the recorded lab booking amount."))
                lab_payment.status = Payment.Status.PAID
                lab_payment.gateway_payment_id = entity.get("id")
            elif event_type == "payment.failed":
                lab_payment.status = Payment.Status.FAILED
                lab_payment.gateway_payment_id = entity.get("id")
            elif event_type == "refund.processed":
                lab_payment.status = Payment.Status.REFUNDED
            lab_payment.save()
            lab_payment.booking.payment_status = lab_payment.status
            lab_payment.booking.save(update_fields=["payment_status", "updated_at"])
            PaymentWebhookEvent.objects.create(
                event_id=event_id,
                event_type=event_type or "",
                lab_payment=lab_payment,
            )
            return lab_payment
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if PaymentWebhookEvent.objects.filter(event_id=event_id).exists():
            return payment
        payment.event_id = event_id
        if event_type == "payment.captured":
            expected_amount = int(payment.amount * 100)
            if entity.get("amount") != expected_amount:
                raise ValidationError(_("Captured amount does not match the recorded order amount."))
            payment.status = Payment.Status.PAID
            payment.gateway_payment_id = entity.get("id")
        elif event_type == "payment.failed":
            payment.status = Payment.Status.FAILED
            payment.gateway_payment_id = entity.get("id")
        elif is_refund_event:
            refund = OrderRefund.objects.select_for_update().filter(payment=payment).first()
            if refund and entity.get("id"):
                if entity.get("amount") is not None and entity["amount"] != int(refund.amount * 100):
                    raise ValidationError(_("Refund amount does not match the recorded order refund."))
                refund.gateway_refund_id = entity["id"]
                if event_type == "refund.processed":
                    refund.status = OrderRefund.Status.PROCESSED
                    payment.status = Payment.Status.REFUNDED
                elif event_type == "refund.failed":
                    refund.status = OrderRefund.Status.FAILED
                refund.save(update_fields=["gateway_refund_id", "status", "updated_at"])
        payment.save()
        PaymentWebhookEvent.objects.create(
            event_id=event_id,
            event_type=event_type or "",
            payment=payment,
        )
        return payment


def approve_vehicle_booking(booking):
    with transaction.atomic():
        booking = VehicleBooking.objects.select_for_update().get(pk=booking.pk)
        vehicle = Vehicle.objects.select_for_update().get(pk=booking.vehicle_id)
        if booking.status != VehicleBooking.Status.REQUESTED:
            raise ValidationError(_("This booking has already been processed."))
        if booking.expires_at <= timezone.now():
            raise ValidationError(_("This booking request has expired."))
        if not vehicle.documents_valid:
            raise ValidationError(_("Current insurance and PUC are required to accept bookings."))
        if not has_required_documents(vehicle.owner):
            raise ValidationError(_("Current Super Admin-approved owner documents are required to accept bookings."))
        existing = VehicleBooking.objects.filter(
            vehicle=booking.vehicle,
            status=VehicleBooking.Status.APPROVED,
        ).exclude(pk=booking.pk)
        start = booking.pickup_at
        end = start + timedelta(hours=float(booking.duration_hours))
        for current in existing:
            current_end = current.pickup_at + timedelta(hours=float(current.duration_hours))
            if start < current_end and current.pickup_at < end:
                raise ValidationError(_("This vehicle is already booked during that time."))
        booking.status = VehicleBooking.Status.APPROVED
        booking.save(update_fields=["status"])
        return booking


def create_upload_signature(user):
    if not settings.CLOUDINARY_URL:
        raise ServiceError(_("Cloudinary is not configured."))
    timestamp = int(timezone.now().timestamp())
    folder = f"innovatefarm/{user.pk}/dealer-media"
    params = {
        "timestamp": timestamp,
        **_cloudinary_folder_params(folder),
        "allowed_formats": "jpg,jpeg,png,webp,mp4,webm",
    }
    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        raise ServiceError(_("Cloudinary credentials are incomplete."))
    signature = cloudinary.utils.api_sign_request(params, config.api_secret)
    return {
        **params,
        "signature": signature,
        "api_key": config.api_key,
        "cloud_name": config.cloud_name,
        "folder": folder,
    }


def create_listing_media_signature(user, kind, listing_id=None):
    limits = {
        "image": ({"jpg", "jpeg", "png", "webp"}, 5 * 1024 * 1024),
        "video": ({"mp4", "webm"}, 50 * 1024 * 1024),
    }
    if kind not in limits:
        raise ValidationError(_("Choose images or video for a listing upload."))
    if not settings.CLOUDINARY_URL:
        raise ServiceError(_("Cloudinary is not configured."))
    formats, max_bytes = limits[kind]
    folder = (
        f"innovatefarm/{user.pk}/listing-media/{listing_id}"
        if listing_id
        else f"innovatefarm/{user.pk}/listing-drafts"
    )
    timestamp = int(timezone.now().timestamp())
    params = {
        "timestamp": timestamp,
        **_cloudinary_folder_params(folder),
        "allowed_formats": ",".join(sorted(formats)),
    }
    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        raise ServiceError(_("Cloudinary credentials are incomplete."))
    return {
        **params,
        "signature": cloudinary.utils.api_sign_request(params, config.api_secret),
        "api_key": config.api_key,
        "cloud_name": config.cloud_name,
        "resource_type": kind,
        "max_file_bytes": max_bytes,
        "expires_at": timestamp + 300,
    }


def verify_listing_media_assets(user, submitted_ids, existing_assets, expected_folder):
    if not isinstance(submitted_ids, list) or len(submitted_ids) > 6:
        raise ValidationError(_("Upload up to five photos and one video."))
    trusted_assets = {
        asset["public_id"]: asset
        for asset in existing_assets
        if isinstance(asset, dict) and asset.get("public_id")
    }
    verified = []
    seen = set()
    for submitted_id in submitted_ids:
        public_id = (
            submitted_id.get("public_id")
            if isinstance(submitted_id, dict)
            else submitted_id
        )
        if (
            not isinstance(public_id, str)
            or not public_id
            or len(public_id) > 512
            or ".." in public_id.split("/")
            or public_id in seen
        ):
            raise ValidationError(_("One or more uploaded media items are invalid."))
        seen.add(public_id)
        if public_id in trusted_assets:
            verified.append(trusted_assets[public_id])
            continue
        if not settings.CLOUDINARY_URL:
            raise ValidationError(_("Cloudinary is not configured. You can save text changes without new media."))
        asset = None
        kind = None
        for candidate_kind in ("image", "video"):
            try:
                asset = cloudinary.api.resource(
                    public_id,
                    resource_type=candidate_kind,
                    type="upload",
                )
            except cloudinary.exceptions.Error:
                continue
            kind = candidate_kind
            break
        if asset is None:
            raise ValidationError(_("An uploaded media file could not be verified. Upload it again."))
        if (
            kind not in {"image", "video"}
            or asset.get("resource_type") != kind
            or asset.get("type") != "upload"
            or not public_id.startswith(f"{expected_folder}/")
            or asset.get("public_id") != public_id
        ):
            raise ValidationError(_("An uploaded media file does not belong to this account."))
        file_format = str(asset.get("format", "")).lower()
        allowed_formats, max_bytes = (
            ({"jpg", "jpeg", "png", "webp"}, 5 * 1024 * 1024)
            if kind == "image"
            else ({"mp4", "webm"}, 50 * 1024 * 1024)
        )
        if file_format not in allowed_formats or not 0 < asset.get("bytes", 0) <= max_bytes:
            raise ValidationError(_("An uploaded file has an unsupported format or exceeds its size limit."))
        secure_url = asset.get("secure_url", "")
        parsed_url = urlsplit(secure_url)
        config = cloudinary.config()
        if (
            parsed_url.scheme != "https"
            or parsed_url.hostname != "res.cloudinary.com"
            or not parsed_url.path.startswith(f"/{config.cloud_name}/{kind}/upload/")
        ):
            raise ValidationError(_("Cloudinary returned an invalid media URL."))
        verified.append(
            {
                "public_id": public_id,
                "secure_url": secure_url,
                "resource_type": kind,
                "format": file_format,
                "bytes": asset["bytes"],
                "width": asset.get("width"),
                "height": asset.get("height"),
                **(
                    {
                        "poster_url": secure_url.replace(
                            "/video/upload/", "/video/upload/so_0/"
                        ).rsplit(".", 1)[0] + ".jpg"
                    }
                    if kind == "video"
                    else {}
                ),
            }
        )
    images = [asset for asset in verified if asset.get("resource_type") == "image"]
    videos = [asset for asset in verified if asset.get("resource_type") == "video"]
    if len(images) > 5 or len(videos) > 1 or len(images) + len(videos) != len(verified):
        raise ValidationError(_("Upload up to five photos and one video."))
    return verified


def verify_cloudinary_media_url(user, url, kind, expected_folder):
    allowed_formats, max_bytes = (
        ({"jpg", "jpeg", "png", "webp"}, 5 * 1024 * 1024)
        if kind == "image"
        else ({"mp4", "webm"}, 50 * 1024 * 1024)
    )
    parsed = urlsplit(url)
    config = cloudinary.config()
    marker = f"/{kind}/upload/"
    if (
        not settings.CLOUDINARY_URL
        or parsed.scheme != "https"
        or parsed.hostname != "res.cloudinary.com"
        or not config.cloud_name
        or not parsed.path.startswith(f"/{config.cloud_name}{marker}")
    ):
        raise ValidationError(_("Choose media uploaded to your Cloudinary account."))
    segments = parsed.path.split(marker, 1)[1].split("/")
    if segments and (segments[0].startswith("v") and segments[0][1:].isdigit()):
        segments.pop(0)
    if not segments or ".." in segments:
        raise ValidationError(_("The uploaded media URL is invalid."))
    filename = segments.pop()
    public_id = "/".join([*segments, filename.rsplit(".", 1)[0]])
    if not public_id.startswith(f"{expected_folder}/"):
        raise ValidationError(_("The uploaded media does not belong to this account."))
    try:
        asset = cloudinary.api.resource(public_id, resource_type=kind, type="upload")
    except cloudinary.exceptions.Error as error:
        raise ValidationError(_("The uploaded media could not be verified.")) from error
    if (
        asset.get("public_id") != public_id
        or asset.get("resource_type") != kind
        or asset.get("type") != "upload"
        or asset.get("secure_url") != url
        or str(asset.get("format", "")).lower() not in allowed_formats
        or not 0 < asset.get("bytes", 0) <= max_bytes
    ):
        raise ValidationError(_("The uploaded media has an unsupported format or size."))
    return asset["secure_url"]


def delete_unreferenced_listing_media(public_ids):
    if not settings.CLOUDINARY_URL:
        logger.warning("Cloudinary media cleanup skipped because Cloudinary is not configured.")
        return
    for public_id in set(public_ids):
        if not public_id or public_id.startswith("legacy:"):
            continue
        referenced = False
        for listing in Listing.objects.only(
            "media_assets", "image_url", "pending_changes"
        ).iterator():
            if any(
                asset.get("public_id") == public_id
                for asset in (
                    (listing.media_assets or [])
                    + (listing.pending_changes.get("media_assets", []) or [])
                )
                if isinstance(asset, dict)
            ) or public_id in listing.image_url:
                referenced = True
                break
        if referenced:
            continue
        try:
            resource_type = "video"
            try:
                cloudinary.api.resource(public_id, resource_type="video", type="upload")
            except cloudinary.exceptions.Error:
                resource_type = "image"
            cloudinary.uploader.destroy(public_id, resource_type=resource_type, type="upload")
        except cloudinary.exceptions.Error:
            logger.exception("Could not remove unreferenced Cloudinary media asset %s", public_id)


def create_document_upload_signature(user):
    if not settings.CLOUDINARY_URL:
        raise ServiceError(_("Cloudinary is not configured."))
    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        raise ServiceError(_("Cloudinary credentials are incomplete."))
    timestamp = int(timezone.now().timestamp())
    folder = f"innovatefarm/verification/{user.pk}"
    params = {
        "timestamp": timestamp,
        **_cloudinary_folder_params(folder),
        "allowed_formats": "pdf,jpg,jpeg,png,webp",
        "type": "authenticated",
    }
    return {
        **params,
        "signature": cloudinary.utils.api_sign_request(params, config.api_secret),
        "api_key": config.api_key,
        "cloud_name": config.cloud_name,
    }


def create_registration_upload_signature(nonce):
    if not settings.CLOUDINARY_URL:
        raise ServiceError(_("Cloudinary is not configured."))
    allowed_characters = (
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_"
    )
    if not nonce or len(nonce) < 32 or any(char not in allowed_characters for char in nonce):
        raise ValidationError(_("Registration upload session is invalid. Reload the page and try again."))
    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        raise ServiceError(_("Cloudinary credentials are incomplete."))
    timestamp = int(timezone.now().timestamp())
    folder = f"innovatefarmeasy360/registrations/{nonce}"
    params = {
        "timestamp": timestamp,
        **_cloudinary_folder_params(folder),
        "allowed_formats": "pdf,jpg,jpeg,png,webp",
        "type": "authenticated",
    }
    return {
        **params,
        "signature": cloudinary.utils.api_sign_request(params, config.api_secret),
        "api_key": config.api_key,
        "cloud_name": config.cloud_name,
    }


def _create_profile_photo_signature(folder):
    if not settings.CLOUDINARY_URL:
        raise ServiceError(_("Cloudinary is not configured."))
    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        raise ServiceError(_("Cloudinary credentials are incomplete."))
    timestamp = int(timezone.now().timestamp())
    params = {
        "timestamp": timestamp,
        **_cloudinary_folder_params(folder),
        "allowed_formats": "jpg,jpeg,png,webp",
    }
    return {
        **params,
        "signature": cloudinary.utils.api_sign_request(params, config.api_secret),
        "api_key": config.api_key,
        "cloud_name": config.cloud_name,
    }


def create_registration_profile_photo_signature(nonce):
    if not nonce or len(nonce) < 32 or any(
        char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for char in nonce
    ):
        raise ValidationError(_("Registration upload session is invalid. Reload the page and try again."))
    return _create_profile_photo_signature(f"innovatefarmeasy360/registrations/{nonce}/profile")


def create_profile_photo_signature(user):
    return _create_profile_photo_signature(f"innovatefarm/{user.pk}/profile-photo")


def _cloudinary_folder_params(folder):
    return {
        "folder": folder,
        "asset_folder": folder,
        "public_id_prefix": folder,
    }


def validate_profile_photo_url(url, expected_folder):
    parsed = urlsplit(url)
    config = cloudinary.config()
    if (
        parsed.scheme != "https"
        or not config.cloud_name
        or parsed.hostname != "res.cloudinary.com"
        or not parsed.path.startswith(f"/{config.cloud_name}/image/upload/")
    ):
        raise ValidationError(_("Choose a profile photo uploaded to your Cloudinary account."))
    path = parsed.path.split("/image/upload/", 1)[1]
    segments = path.split("/")
    if segments and segments[0].startswith("v") and segments[0][1:].isdigit():
        segments.pop(0)
    if not segments or ".." in segments:
        raise ValidationError(_("The uploaded profile photo is not valid."))
    filename = segments.pop()
    public_id = "/".join([*segments, filename.rsplit(".", 1)[0]])
    if not public_id.startswith(f"{expected_folder}/"):
        raise ValidationError(_("The uploaded profile photo is not valid for this account."))
    try:
        asset = cloudinary.api.resource(public_id, resource_type="image", type="upload")
    except cloudinary.exceptions.Error as error:
        raise ValidationError(_("The uploaded profile photo could not be verified.")) from error
    if (
        asset.get("bytes", 0) > 5 * 1024 * 1024
        or asset.get("format", "").lower() not in {"jpg", "jpeg", "png", "webp"}
        or asset.get("secure_url") != url
    ):
        raise ValidationError(_("Choose an unmodified JPEG, PNG or WebP profile photo under 5 MB."))
    return asset["secure_url"]


def validate_private_upload(public_id, expected_folder, file_format, allowed_formats):
    if (
        not public_id.startswith(f"{expected_folder}/")
        or ".." in public_id.split("/")
        or file_format.lower() not in allowed_formats
    ):
        raise ValidationError(_("The uploaded private file is not valid for this submission."))
    try:
        asset = cloudinary.api.resource(public_id, resource_type="raw", type="authenticated")
    except cloudinary.exceptions.Error:
        try:
            asset = cloudinary.api.resource(public_id, resource_type="image", type="authenticated")
        except cloudinary.exceptions.Error as error:
            logger.exception("Could not verify private Cloudinary upload")
            raise ServiceError(_("We could not verify the uploaded file. Please upload it again.")) from error
    if (
        asset.get("public_id") != public_id
        or asset.get("type") != "authenticated"
        or asset.get("bytes", 0) > 10 * 1024 * 1024
        or asset.get("format", "").lower() not in allowed_formats
    ):
        raise ValidationError(_("The uploaded file exceeds the supported type or 10 MB size limit."))
    return asset


def create_lab_report_upload_signature(user, booking):
    if booking.lab.user_id != user.pk:
        raise ValidationError(_("Only the laboratory for this booking can upload its report."))
    if not settings.CLOUDINARY_URL:
        raise ServiceError(_("Cloudinary is not configured."))
    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        raise ServiceError(_("Cloudinary credentials are incomplete."))
    timestamp = int(timezone.now().timestamp())
    folder = f"innovatefarmeasy360/lab-reports/{booking.lab_id}/{booking.pk}"
    params = {
        "timestamp": timestamp,
        **_cloudinary_folder_params(folder),
        "allowed_formats": "pdf",
        "type": "authenticated",
    }
    return {
        **params,
        "signature": cloudinary.utils.api_sign_request(params, config.api_secret),
        "api_key": config.api_key,
        "cloud_name": config.cloud_name,
        "folder": folder,
    }


def create_lab_razorpay_order(booking):
    if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
        raise ServiceError(_("Razorpay is not configured. Choose cash or contact the laboratory."))
    client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
    result = client.order.create(
        {
            "amount": int(booking.amount * 100),
            "currency": "INR",
            "receipt": f"lab-{booking.pk}",
            "notes": {"lab_booking_id": str(booking.pk)},
        }
    )
    payment = LabPayment.objects.create(
        booking=booking,
        gateway_order_id=result["id"],
        amount=booking.amount,
    )
    return payment


def verify_lab_razorpay_payment(payment, order_id, payment_id, signature):
    if not settings.RAZORPAY_KEY_SECRET:
        raise ServiceError(_("Razorpay payment verification is not configured."))
    if payment.gateway_order_id != order_id:
        raise ValidationError(_("The payment does not match this laboratory booking."))
    client = razorpay.Client(auth=(settings.RAZORPAY_KEY_ID, settings.RAZORPAY_KEY_SECRET))
    try:
        client.utility.verify_payment_signature(
            {
                "razorpay_order_id": order_id,
                "razorpay_payment_id": payment_id,
                "razorpay_signature": signature,
            }
        )
    except razorpay.errors.SignatureVerificationError as error:
        raise ValidationError(_("Payment signature verification failed.")) from error
    with transaction.atomic():
        locked = LabPayment.objects.select_for_update().select_related("booking").get(pk=payment.pk)
        if locked.status != Payment.Status.PAID:
            locked.gateway_payment_id = payment_id
            locked.status = Payment.Status.PAID
            locked.save(update_fields=["gateway_payment_id", "status", "updated_at"])
            locked.booking.payment_status = Payment.Status.PAID
            locked.booking.save(update_fields=["payment_status", "updated_at"])
        return locked


def transition_driver_trip(trip, action, actor):
    with transaction.atomic():
        profile = DriverProfile.objects.select_for_update().get(pk=trip.driver_id)
        locked = DriverTrip.objects.select_for_update().select_related("requester", "vehicle").get(pk=trip.pk)
        if actor.pk != profile.user_id:
            raise ValidationError(_("Only the assigned driver can update this trip."))
        if action == "accept":
            if not profile.approved or not profile.is_available:
                raise ValidationError(_("Your driver profile must be approved and available."))
            if profile.licence_expiry < timezone.localdate():
                raise ValidationError(_("Your driving licence has expired and cannot be used to accept trips."))
            if locked.expires_at <= timezone.now():
                raise ValidationError(_("This trip request has expired."))
            if locked.status != DriverTrip.Status.REQUESTED:
                raise ValidationError(_("This trip request has already been processed."))
            active = DriverTrip.objects.filter(
                driver=profile,
                status__in=[DriverTrip.Status.ACCEPTED, DriverTrip.Status.IN_PROGRESS],
            ).exclude(pk=locked.pk)
            if active.exists():
                raise ValidationError(
                    _("This trip overlaps another accepted trip; the driver already has an active trip."))
            locked.status = DriverTrip.Status.ACCEPTED
        elif action == "reject" and locked.status == DriverTrip.Status.REQUESTED:
            locked.status = DriverTrip.Status.REJECTED
        elif action == "start" and locked.status == DriverTrip.Status.ACCEPTED:
            locked.status = DriverTrip.Status.IN_PROGRESS
        elif action == "complete" and locked.status == DriverTrip.Status.IN_PROGRESS:
            locked.status = DriverTrip.Status.COMPLETED
        else:
            raise ValidationError(_("This trip status cannot be changed that way."))
        locked.save(update_fields=["status", "updated_at"])
        return locked


def validate_verification_asset(
    user, kind, public_id, resource_type, file_format, brand_name=""
):
    folder = f"innovatefarm/verification/{user.pk}/"
    if (
        not public_id.startswith(folder)
        or ".." in public_id.split("/")
        or kind not in VerificationDocument.Kind.values
        or resource_type not in {"image", "raw"}
        or file_format.lower() not in {"pdf", "jpg", "jpeg", "png", "webp"}
    ):
        raise ValidationError(_("The uploaded document is not a supported file for this account."))
    try:
        asset = cloudinary.api.resource(
            public_id,
            resource_type=resource_type,
            type="authenticated",
        )
    except cloudinary.exceptions.Error as error:
        logger.exception("Could not verify uploaded document in Cloudinary")
        raise ServiceError(_("We could not verify the uploaded file. Please upload it again.")) from error
    if (
        asset.get("public_id") != public_id
        or asset.get("type") != "authenticated"
        or asset.get("bytes", 0) > 10 * 1024 * 1024
        or asset.get("format", "").lower() not in {"pdf", "jpg", "jpeg", "png", "webp"}
    ):
        raise ValidationError(_("The uploaded document exceeds allowed type or size limits."))
    if kind == VerificationDocument.Kind.DEALER_BRAND_AUTH:
        authorised_brands = {
            brand.strip().casefold()
            for brand in user.dealer_brands.split(",")
            if brand.strip()
        }
        if (
            user.role != User.Role.TRACTOR_DEALER
            or brand_name.strip().casefold() not in authorised_brands
        ):
            raise ValidationError(_("Choose one of the tractor brands on your dealer profile."))
    elif brand_name:
        raise ValidationError(_("Only a brand authorisation document can name a brand."))
    return VerificationDocument.objects.create(
        user=user,
        kind=kind,
        brand_name=brand_name.strip(),
        public_id=public_id,
        resource_type=resource_type,
        file_format=asset["format"].lower(),
    )
