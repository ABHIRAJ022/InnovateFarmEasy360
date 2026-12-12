import hashlib
import hmac
import logging
import secrets
from smtplib import SMTPException
from datetime import timedelta
from decimal import Decimal

import cloudinary
import cloudinary.api
import cloudinary.exceptions
import cloudinary.utils
import razorpay
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import (
    Listing,
    DriverProfile,
    DriverTrip,
    LabBooking,
    LabPayment,
    LabProfile,
    LabReport,
    Notification,
    Order,
    OTPChallenge,
    Payment,
    SellerLedger,
    User,
    VerificationDocument,
    VehicleBooking,
    Vehicle,
)

logger = logging.getLogger(__name__)
OTP_EXPIRY = timedelta(minutes=10)
OTP_COOLDOWN = timedelta(seconds=60)
OTP_HOURLY_LIMIT = 5


class ServiceError(Exception):
    pass


def notify(user, message, url="/dashboard/"):
    notification = Notification.objects.create(recipient=user, message=message, url=url)
    if settings.EMAIL_HOST_USER:
        try:
            send_mail(
                "InnovateFarmEasy360 notification",
                message,
                settings.DEFAULT_FROM_EMAIL,
                [user.email],
                fail_silently=False,
            )
        except (OSError, SMTPException):
            logger.exception("Could not email notification to user %s", user.pk)
    else:
        logger.warning("Email notification skipped because EMAIL_HOST_USER is not configured.")
    return notification


def issue_otp(email, purpose, ip_address):
    now = timezone.now()
    email = email.strip().lower()
    hour_ago = now - timedelta(hours=1)
    sent = OTPChallenge.objects.filter(created_at__gte=hour_ago)
    if sent.filter(email__iexact=email).count() >= OTP_HOURLY_LIMIT:
        raise ServiceError("Too many codes requested for this email. Try again later.")
    if ip_address and sent.filter(ip_address=ip_address).count() >= OTP_HOURLY_LIMIT * 3:
        raise ServiceError("Too many codes requested from this network. Try again later.")
    recent = (
        OTPChallenge.objects.filter(email__iexact=email, purpose=purpose, created_at__gte=now - OTP_COOLDOWN)
        .order_by("-created_at")
        .first()
    )
    if recent:
        raise ServiceError("Please wait 60 seconds before requesting another code.")
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge = OTPChallenge.objects.create(
        email=email,
        purpose=purpose,
        code_hash=make_password(code),
        ip_address=ip_address,
        expires_at=now + OTP_EXPIRY,
    )
    try:
        send_mail(
            "Your InnovateFarmEasy360 verification code",
            f"Your verification code is {code}. It expires in 10 minutes and can be used once.",
            settings.DEFAULT_FROM_EMAIL,
            [email],
            fail_silently=False,
        )
    except (OSError, SMTPException) as error:
        challenge.delete()
        logger.exception("Could not send OTP email")
        raise ServiceError("We could not send the email. Check the email configuration and try again.") from error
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
    quantity = Order._meta.get_field("quantity").clean(quantity, None)
    if quantity <= 0:
        raise ValidationError("Quantity must be greater than zero.")
    payment_method = Order._meta.get_field("payment_method").clean(payment_method, None)
    with transaction.atomic():
        listing = (
            Listing.objects.select_for_update()
            .filter(pk=listing_id, active=True)
            .exclude(seller__role=User.Role.PHARMA, seller__licence_verified=False)
            .first()
        )
        if not listing:
            raise ValidationError("This listing is no longer available.")
        if listing.seller_id == buyer.pk:
            raise ValidationError("You cannot purchase your own listing.")
        changed = Listing.objects.filter(pk=listing.pk, active=True, quantity__gte=quantity).update(
            quantity=F("quantity") - quantity
        )
        if changed != 1:
            raise ValidationError("There is not enough stock for that quantity.")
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
            payment_method=payment_method,
        )
        SellerLedger.objects.create(order=order, seller=listing.seller, amount_owed=total)
        notify(listing.seller, f"New order for {listing.title}.", "/dashboard/")
        return order


def rollback_unpaid_order(order):
    with transaction.atomic():
        locked = Order.objects.select_for_update().get(pk=order.pk)
        if locked.status != Order.Status.PLACED or locked.payments.exists():
            return False
        Listing.objects.filter(pk=locked.listing_id).update(quantity=F("quantity") + locked.quantity)
        SellerLedger.objects.filter(order=locked).delete()
        locked.delete()
        return True


def create_razorpay_order(order):
    if not settings.RAZORPAY_KEY_ID or not settings.RAZORPAY_KEY_SECRET:
        raise ServiceError("Razorpay is not configured. Choose cash on delivery or contact the site administrator.")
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
        raise ServiceError("Razorpay payment verification is not configured.")
    if payment.gateway_order_id != razorpay_order_id:
        raise ValidationError("The payment does not match this order.")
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
        raise ValidationError("Payment signature verification failed.") from error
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
    entity = event_payload.get("payment", {}).get("entity", {})
    payment_id = entity.get("id")
    if event_type == "refund.processed":
        entity = event_payload.get("refund", {}).get("entity", {})
        payment = Payment.objects.filter(gateway_payment_id=entity.get("payment_id")).first()
        lab_payment = LabPayment.objects.filter(gateway_payment_id=entity.get("payment_id")).first()
    else:
        payment = Payment.objects.filter(gateway_order_id=entity.get("order_id")).first()
        lab_payment = LabPayment.objects.filter(gateway_order_id=entity.get("order_id")).first()
    if not event_id or not (payment or lab_payment):
        raise ValidationError("Webhook is missing its event or matching payment identifier.")
    if lab_payment and not payment:
        with transaction.atomic():
            lab_payment = LabPayment.objects.select_for_update().select_related("booking").get(pk=lab_payment.pk)
            if LabPayment.objects.filter(event_id=event_id).exists() or Payment.objects.filter(event_id=event_id).exists():
                return lab_payment
            lab_payment.event_id = event_id
            if event_type == "payment.captured":
                if entity.get("amount") != int(lab_payment.amount * 100):
                    raise ValidationError("Captured amount does not match the recorded lab booking amount.")
                lab_payment.status = Payment.Status.PAID
                lab_payment.gateway_payment_id = payment_id
            elif event_type == "payment.failed":
                lab_payment.status = Payment.Status.FAILED
                lab_payment.gateway_payment_id = payment_id
            elif event_type == "refund.processed":
                lab_payment.status = Payment.Status.REFUNDED
            lab_payment.save()
            lab_payment.booking.payment_status = lab_payment.status
            lab_payment.booking.save(update_fields=["payment_status", "updated_at"])
            return lab_payment
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)
        if Payment.objects.filter(event_id=event_id).exists() or LabPayment.objects.filter(event_id=event_id).exists():
            return payment
        payment.event_id = event_id
        if event_type == "payment.captured":
            expected_amount = int(payment.amount * 100)
            if entity.get("amount") != expected_amount:
                raise ValidationError("Captured amount does not match the recorded order amount.")
            payment.status = Payment.Status.PAID
            payment.gateway_payment_id = payment_id
        elif event_type == "payment.failed":
            payment.status = Payment.Status.FAILED
            payment.gateway_payment_id = payment_id
        elif event_type == "refund.processed":
            payment.status = Payment.Status.REFUNDED
        payment.save()
        return payment


def approve_vehicle_booking(booking):
    with transaction.atomic():
        booking = VehicleBooking.objects.select_for_update().get(pk=booking.pk)
        Vehicle.objects.select_for_update().get(pk=booking.vehicle_id)
        if booking.status != VehicleBooking.Status.REQUESTED:
            raise ValidationError("This booking has already been processed.")
        existing = VehicleBooking.objects.filter(
            vehicle=booking.vehicle,
            status=VehicleBooking.Status.APPROVED,
        ).exclude(pk=booking.pk)
        start = booking.pickup_at
        end = start + timedelta(hours=float(booking.duration_hours))
        for current in existing:
            current_end = current.pickup_at + timedelta(hours=float(current.duration_hours))
            if start < current_end and current.pickup_at < end:
                raise ValidationError("This vehicle is already booked during that time.")
        booking.status = VehicleBooking.Status.APPROVED
        booking.save(update_fields=["status"])
        return booking


def create_upload_signature():
    if not settings.CLOUDINARY_URL:
        raise ServiceError("Cloudinary is not configured.")
    if not settings.CLOUDINARY_UPLOAD_PRESET:
        raise ServiceError("Configure a restricted Cloudinary upload preset before uploading media.")
    timestamp = int(timezone.now().timestamp())
    params = {
        "timestamp": timestamp,
        "folder": "innovatefarm",
        "upload_preset": settings.CLOUDINARY_UPLOAD_PRESET,
        "allowed_formats": "jpg,jpeg,png,webp,mp4,webm",
    }
    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        raise ServiceError("Cloudinary credentials are incomplete.")
    signature = cloudinary.utils.api_sign_request(params, config.api_secret)
    return {
        **params,
        "signature": signature,
        "api_key": config.api_key,
        "cloud_name": config.cloud_name,
    }


def create_document_upload_signature(user):
    if not settings.CLOUDINARY_URL or not settings.CLOUDINARY_UPLOAD_PRESET:
        raise ServiceError("Configure Cloudinary and a restricted upload preset before submitting documents.")
    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        raise ServiceError("Cloudinary credentials are incomplete.")
    timestamp = int(timezone.now().timestamp())
    params = {
        "timestamp": timestamp,
        "folder": f"innovatefarm/verification/{user.pk}",
        "upload_preset": settings.CLOUDINARY_UPLOAD_PRESET,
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
    if not settings.CLOUDINARY_URL or not settings.CLOUDINARY_UPLOAD_PRESET:
        raise ServiceError("Configure Cloudinary and a restricted upload preset before uploading documents.")
    if not nonce or len(nonce) < 32 or any(char not in "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_" for char in nonce):
        raise ValidationError("Registration upload session is invalid. Reload the page and try again.")
    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        raise ServiceError("Cloudinary credentials are incomplete.")
    timestamp = int(timezone.now().timestamp())
    params = {
        "timestamp": timestamp,
        "folder": f"innovatefarmeasy360/registrations/{nonce}",
        "upload_preset": settings.CLOUDINARY_UPLOAD_PRESET,
        "allowed_formats": "pdf,jpg,jpeg,png,webp",
        "type": "authenticated",
    }
    return {
        **params,
        "signature": cloudinary.utils.api_sign_request(params, config.api_secret),
        "api_key": config.api_key,
        "cloud_name": config.cloud_name,
    }


def validate_private_upload(public_id, expected_folder, file_format, allowed_formats):
    if (
        not public_id.startswith(f"{expected_folder}/")
        or ".." in public_id.split("/")
        or file_format.lower() not in allowed_formats
    ):
        raise ValidationError("The uploaded private file is not valid for this submission.")
    try:
        asset = cloudinary.api.resource(public_id, resource_type="raw", type="authenticated")
    except cloudinary.exceptions.Error:
        try:
            asset = cloudinary.api.resource(public_id, resource_type="image", type="authenticated")
        except cloudinary.exceptions.Error as error:
            logger.exception("Could not verify private Cloudinary upload")
            raise ServiceError("We could not verify the uploaded file. Please upload it again.") from error
    if (
        asset.get("public_id") != public_id
        or asset.get("type") != "authenticated"
        or asset.get("bytes", 0) > 10 * 1024 * 1024
        or asset.get("format", "").lower() not in allowed_formats
    ):
        raise ValidationError("The uploaded file exceeds the supported type or 10 MB size limit.")
    return asset


def create_lab_report_upload_signature(user, booking):
    if booking.lab.user_id != user.pk:
        raise ValidationError("Only the laboratory for this booking can upload its report.")
    if not settings.CLOUDINARY_URL or not settings.CLOUDINARY_UPLOAD_PRESET:
        raise ServiceError("Configure Cloudinary and a restricted upload preset before uploading reports.")
    config = cloudinary.config()
    if not config.api_key or not config.api_secret or not config.cloud_name:
        raise ServiceError("Cloudinary credentials are incomplete.")
    timestamp = int(timezone.now().timestamp())
    folder = f"innovatefarmeasy360/lab-reports/{booking.lab_id}/{booking.pk}"
    params = {
        "timestamp": timestamp,
        "folder": folder,
        "upload_preset": settings.CLOUDINARY_UPLOAD_PRESET,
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
        raise ServiceError("Razorpay is not configured. Choose cash or contact the laboratory.")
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
        raise ServiceError("Razorpay payment verification is not configured.")
    if payment.gateway_order_id != order_id:
        raise ValidationError("The payment does not match this laboratory booking.")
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
        raise ValidationError("Payment signature verification failed.") from error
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
            raise ValidationError("Only the assigned driver can update this trip.")
        if action == "accept":
            if not profile.approved or not profile.is_available:
                raise ValidationError("Your driver profile must be approved and available.")
            if profile.licence_expiry < timezone.localdate():
                raise ValidationError("Your driving licence has expired and cannot be used to accept trips.")
            if locked.status != DriverTrip.Status.REQUESTED:
                raise ValidationError("This trip request has already been processed.")
            start = locked.pickup_at
            end = start + timedelta(hours=float(locked.duration_hours))
            active = DriverTrip.objects.filter(
                driver=profile,
                status__in=[DriverTrip.Status.ACCEPTED, DriverTrip.Status.IN_PROGRESS],
            ).exclude(pk=locked.pk)
            for other in active:
                other_end = other.pickup_at + timedelta(hours=float(other.duration_hours))
                if start < other_end and other.pickup_at < end:
                    raise ValidationError("This trip overlaps another accepted trip.")
            locked.status = DriverTrip.Status.ACCEPTED
        elif action == "reject" and locked.status == DriverTrip.Status.REQUESTED:
            locked.status = DriverTrip.Status.REJECTED
        elif action == "start" and locked.status == DriverTrip.Status.ACCEPTED:
            locked.status = DriverTrip.Status.IN_PROGRESS
        elif action == "complete" and locked.status == DriverTrip.Status.IN_PROGRESS:
            locked.status = DriverTrip.Status.COMPLETED
        else:
            raise ValidationError("This trip status cannot be changed that way.")
        locked.save(update_fields=["status", "updated_at"])
        return locked

def validate_verification_asset(user, kind, public_id, resource_type, file_format):
    folder = f"innovatefarm/verification/{user.pk}/"
    if (
        not public_id.startswith(folder)
        or ".." in public_id.split("/")
        or kind not in VerificationDocument.Kind.values
        or resource_type not in {"image", "raw"}
        or file_format.lower() not in {"pdf", "jpg", "jpeg", "png", "webp"}
    ):
        raise ValidationError("The uploaded document is not a supported file for this account.")
    try:
        asset = cloudinary.api.resource(
            public_id,
            resource_type=resource_type,
            type="authenticated",
        )
    except cloudinary.exceptions.Error as error:
        logger.exception("Could not verify uploaded document in Cloudinary")
        raise ServiceError("We could not verify the uploaded file. Please upload it again.") from error
    if (
        asset.get("public_id") != public_id
        or asset.get("type") != "authenticated"
        or asset.get("bytes", 0) > 10 * 1024 * 1024
        or asset.get("format", "").lower() not in {"pdf", "jpg", "jpeg", "png", "webp"}
    ):
        raise ValidationError("The uploaded document exceeds allowed type or size limits.")
    return VerificationDocument.objects.create(
        user=user,
        kind=kind,
        public_id=public_id,
        resource_type=resource_type,
        file_format=asset["format"].lower(),
    )
