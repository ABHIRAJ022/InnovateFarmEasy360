import cloudinary.utils
import hashlib
import hmac
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from smtplib import SMTPException
from threading import Barrier
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import AnonymousUser
from django.contrib.auth.hashers import check_password
from django.core import mail
from django.core.management import call_command
from django.core.signals import got_request_exception
from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError, close_old_connections, transaction
from django.http import HttpResponse
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override
from django.templatetags.static import static
from django.conf import settings
from django.contrib.staticfiles import finders

from .models import (
    AdminAuditLog,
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
    LabBooking,
    LabPayment,
    LabProfile,
    LabReport,
    LabTest,
    Listing,
    LoginAttempt,
    Notification,
    Order,
    OrderRefund,
    OTPChallenge,
    Payment,
    PaymentWebhookEvent,
    PayoutDetails,
    Review,
    ServiceArea,
    StockMovement,
    TractorEnquiry,
    TractorListing,
    User,
    Vehicle,
    VehicleBooking,
    VerificationDocument,
)
from .forms import ROLE_DOCUMENT_KINDS, RegistrationForm, TractorListingForm, VerificationDocumentForm
from .document_gates import document_gate_for, has_required_documents
from .services import (
    ServiceError,
    approve_vehicle_booking,
    create_order,
    create_document_upload_signature,
    create_upload_signature,
    create_razorpay_order,
    create_lab_razorpay_order,
    issue_otp,
    notify,
    process_razorpay_webhook,
    validate_verification_asset,
    verify_otp,
    transition_driver_trip,
    verify_lab_razorpay_payment,
    verify_cloudinary_media_url,
    verify_listing_media_assets,
)


def registration_data(role=User.Role.FARMER, **overrides):
    data = {
        "first_name": "Asha",
        "last_name": "Patel",
        "email": "member@example.test",
        "phone": "+919876543210",
        "address": "Farm road",
        "village": "Nava",
        "district": "Ahmedabad",
        "pincode": "380001",
        "state": "Gujarat",
        "preferred_language": "en",
        "terms_accepted": "on",
        "password": "StrongPassword123!",
        "password_confirm": "StrongPassword123!",
    }
    role_data = {
        User.Role.FARMER: {
            "farm_location": "Nava farm",
            "land_area_acres": "3.5",
            "main_crops": "Wheat, cotton",
        },
        User.Role.SHOPKEEPER: {"business_name": "Local Shop"},
        User.Role.PHARMA: {
            "business_name": "Agri Care",
            "licence_number": "LIC-123",
            "licence_expiry": (timezone.localdate() + timedelta(days=365)).isoformat(),
        },
        User.Role.COMPANY: {
            "business_name": "Local Mill",
            "business_type": "Mill",
            "authorised_person": "Asha Patel",
        },
        User.Role.WORKER: {
            "skills": "Harvesting",
            "daily_wage": "500",
            "service_area": "Ahmedabad",
        },
        User.Role.DELIVERY: {
            "delivery_vehicle_type": "Two-wheeler",
            "delivery_vehicle_number": "GJ01AB1234",
            "service_area": "Ahmedabad",
        },
        User.Role.VEHICLE: {
            "business_name": "Farm Transport",
            "vehicle_type": "Truck",
            "vehicle_number": "GJ01AA1234",
            "vehicle_capacity_kg": "1000",
            "vehicle_rate_per_km": "10",
            "vehicle_listing_type": "rent",
            "vehicle_insurance_expiry": (timezone.localdate() + timedelta(days=365)).isoformat(),
            "vehicle_puc_expiry": (timezone.localdate() + timedelta(days=365)).isoformat(),
        },
        User.Role.DRIVER: {
            "licence_number": "DL-100",
            "licence_type": "LMV",
            "licence_expiry": (timezone.localdate() + timedelta(days=365)).isoformat(),
            "experience_years": "4",
            "service_districts": "Ahmedabad",
            "licence_photo_id": "registrations/nonce/licence",
            "licence_photo_format": "pdf",
        },
        User.Role.LAB_OWNER: {
            "lab_name": "Soil Lab",
            "registration_number": "LAB-100",
            "lab_address": "Ahmedabad, Gujarat",
            "service_areas": "Ahmedabad",
            "lab_document_id": "registrations/nonce/accreditation",
            "lab_document_format": "pdf",
        },
        User.Role.TRACTOR_DEALER: {
            "business_name": "Patel Tractors",
            "authorised_person": "Asha Patel",
            "dealer_brands": "Mahindra, Sonalika",
            "service_area": "Ahmedabad, Gandhinagar",
        },
        User.Role.EQUIPMENT_DEALER: {
            "business_name": "Farm Tools",
            "authorised_person": "Asha Patel",
            "dealer_categories": "trolleys, ploughs, rotavators",
            "service_area": "Ahmedabad",
        },
    }
    data.update(role_data.get(role, {}))
    data.update(overrides)
    return data


def force_login_admin(client, user):
    client.force_login(user)
    session = client.session
    session["admin_otp_verified"] = True
    session.save()


def add_approved_delivery_licence(user):
    return VerificationDocument.objects.create(
        user=user,
        kind=VerificationDocument.Kind.DRIVING_LICENCE,
        expires_on=timezone.localdate() + timedelta(days=365),
        public_id=f"innovatefarm/verification/{user.pk}/approved-driving-licence",
        resource_type="raw",
        file_format="pdf",
        status=VerificationDocument.Status.VERIFIED,
    )


class CodespacesSecurityTests(TestCase):
    @override_settings(
        ALLOWED_HOSTS=[".app.github.dev", "localhost", "127.0.0.1"],
        CSRF_TRUSTED_ORIGINS=[
            "https://*.app.github.dev",
            "https://localhost:8000",
            "http://localhost:8000",
        ],
        USE_X_FORWARDED_HOST=True,
        SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
        CSRF_COOKIE_SECURE=True,
        SESSION_COOKIE_SECURE=True,
        SECURE_SSL_REDIRECT=False,
    )
    def test_registration_and_language_posts_accept_forwarded_codespaces_origin(self):
        host = "farm-workspace-123-8000.app.github.dev"
        headers = {
            "HTTP_HOST": "localhost:8000",
            "HTTP_X_FORWARDED_HOST": host,
            "HTTP_X_FORWARDED_PROTO": "https",
        }
        client = Client(enforce_csrf_checks=True)
        response = client.get(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            secure=True,
            **headers,
        )
        self.assertEqual(response.status_code, 200)
        csrf_token = re.search(
            rb'name="csrfmiddlewaretoken" value="([^"]+)"',
            response.content,
        ).group(1).decode()

        response = client.post(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            {"csrfmiddlewaretoken": csrf_token},
            secure=True,
            HTTP_ORIGIN=f"https://{host}",
            **headers,
        )
        self.assertEqual(response.status_code, 200)

        response = client.post(
            reverse("set_language"),
            {"csrfmiddlewaretoken": csrf_token, "language": "hi", "next": "/"},
            secure=True,
            HTTP_ORIGIN=f"https://{host}",
            **headers,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], "/")

        user = User.objects.create_user(
            email="csrf-login@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            is_active=True,
            email_verified=True,
        )
        response = client.get(reverse("login"), secure=True, **headers)
        csrf_token = re.search(
            rb'name="csrfmiddlewaretoken" value="([^"]+)"',
            response.content,
        ).group(1).decode()
        response = client.post(
            reverse("login"),
            {
                "csrfmiddlewaretoken": csrf_token,
                "email": user.email,
                "password": "StrongPassword123!",
            },
            secure=True,
            HTTP_ORIGIN=f"https://{host}",
            **headers,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))
        response = client.get(reverse("home"), secure=True, **headers)
        csrf_token = re.search(
            rb'name="csrfmiddlewaretoken" value="([^"]+)"',
            response.content,
        ).group(1).decode()
        response = client.post(
            reverse("logout"),
            {"csrfmiddlewaretoken": csrf_token},
            secure=True,
            HTTP_ORIGIN=f"https://{host}",
            **headers,
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))

    @override_settings(
        ALLOWED_HOSTS=["localhost", "127.0.0.1"],
        CSRF_TRUSTED_ORIGINS=[],
        USE_X_FORWARDED_HOST=False,
        SECURE_SSL_REDIRECT=False,
    )
    def test_untrusted_forwarded_origin_logs_the_csrf_failure_reason(self):
        host = "farm-workspace-123-8000.app.github.dev"
        client = Client(enforce_csrf_checks=True)
        response = client.get("/register/farmer/", secure=True, HTTP_HOST="localhost:8000")
        csrf_token = re.search(
            rb'name="csrfmiddlewaretoken" value="([^"]+)"',
            response.content,
        ).group(1).decode()

        with self.assertLogs("django.security.csrf", level="WARNING") as captured:
            response = client.post(
                "/register/farmer/",
                {"csrfmiddlewaretoken": csrf_token},
                secure=True,
                HTTP_HOST="localhost:8000",
                HTTP_X_FORWARDED_HOST=host,
                HTTP_X_FORWARDED_PROTO="https",
                HTTP_ORIGIN=f"https://{host}",
            )
        self.assertEqual(response.status_code, 403)
        self.assertIn("Origin checking failed", captured.output[0])
        self.assertIn("does not match any trusted origins", captured.output[0])


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AuthenticationTests(TestCase):
    def test_compiled_hindi_catalog_translates_shared_navigation(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "hi"
        response = self.client.get(reverse("home"))
        self.assertContains(response, '<html lang="hi">')
        self.assertContains(response, "बाज़ार")
        self.assertContains(response, "पंजीकरण")

    def test_compiled_gujarati_catalog_translates_shared_navigation(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "gu"
        response = self.client.get(reverse("home"))
        self.assertContains(response, '<html lang="gu">')
        self.assertContains(response, "બજાર")
        self.assertContains(response, "નોંધણી")

    def test_notifications_use_the_recipient_language_for_email_and_in_app(self):
        for language, translated_message in (
            ("hi", "आपका ऑर्डर पहुँचा दिया गया है।"),
            ("gu", "તમારો ઓર્ડર પહોંચાડવામાં આવ્યો છે."),
        ):
            with self.subTest(language=language):
                recipient = User.objects.create_user(
                    email=f"{language}@example.test",
                    password="StrongPassword123!",
                    role=User.Role.FARMER,
                    preferred_language=language,
                )
                notification = notify(recipient, "Your order has been delivered.")
                self.assertEqual(notification.message, translated_message)
                self.assertIn(translated_message, mail.outbox[-1].body)

    def test_dynamic_notification_uses_the_recipient_language(self):
        recipient = User.objects.create_user(
            email="recipient@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            preferred_language="hi",
        )
        status = DriverTrip.Status.ACCEPTED.label
        with override("en"):
            notification = notify(
                recipient,
                lambda: f"Driver trip request status: {status}.",
            )
        self.assertNotIn("Driver trip request status", notification.message)
        self.assertRegex(notification.message, r"[\u0900-\u097f]")

    def test_registration_verifies_email_but_waits_for_account_approval(self):
        response = self.client.post(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            registration_data(email="asha@example.test"),
        )
        self.assertRedirects(response, reverse("verify_otp"))
        user = User.objects.get(email="asha@example.test")
        self.assertFalse(user.is_active)
        challenge = OTPChallenge.objects.get(email=user.email)
        code = re.search(r"\b(\d{6})\b", mail.outbox[0].body).group(1)
        self.assertNotEqual(challenge.code_hash, code)
        self.assertTrue(check_password(code, challenge.code_hash))

        response = self.client.post(reverse("verify_otp"), {"code": code})
        user.refresh_from_db()
        challenge.refresh_from_db()
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("account_status"))
        self.assertFalse(user.is_active)
        self.assertEqual(user.account_status, User.AccountStatus.PENDING)
        self.assertTrue(user.email_verified)
        self.assertIsNotNone(challenge.consumed_at)
        self.assertFalse(verify_otp(user.email, OTPChallenge.Purpose.VERIFY, code))

    def test_registration_only_renders_fields_for_selected_role(self):
        farmer = self.client.get(reverse("register", kwargs={"role": User.Role.FARMER}))
        self.assertContains(farmer, "First name")
        self.assertNotContains(farmer, "Business name")
        self.assertNotContains(farmer, "Licence number")
        self.assertNotContains(farmer, "Skills")
        self.assertNotContains(farmer, "Daily wage")

        pharma = self.client.get(reverse("register", kwargs={"role": User.Role.PHARMA}))
        self.assertContains(pharma, "Business name")
        self.assertContains(pharma, "Licence number")
        self.assertNotContains(pharma, "Daily wage")

        worker = self.client.get(reverse("register", kwargs={"role": User.Role.WORKER}))
        self.assertContains(worker, "Skills")
        self.assertContains(worker, "Daily wage")
        self.assertNotContains(worker, "Licence number")

    def test_role_specific_registration_fields_are_required_and_unrelated_fields_hidden(self):
        farmer = self.client.get(reverse("register", kwargs={"role": User.Role.FARMER}))
        self.assertContains(farmer, "Farm location")
        self.assertContains(farmer, "Land area in acres")
        self.assertNotContains(farmer, "Business type")
        company = self.client.get(reverse("register", kwargs={"role": User.Role.COMPANY}))
        self.assertContains(company, "Authorised person")
        self.assertContains(company, "Business type")
        self.assertContains(company, "Business logo")
        missing_farm_data = registration_data()
        for field in ("farm_location", "land_area_acres", "main_crops"):
            missing_farm_data.pop(field)
        response = self.client.post(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            missing_farm_data,
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(User.objects.filter(email="member@example.test").exists())

    def test_registration_keeps_pending_users_on_their_approval_status(self):
        role_fields = {
            User.Role.FARMER: {},
            User.Role.SHOPKEEPER: {"business_name": "Local Shop"},
            User.Role.PHARMA: {"business_name": "Agri Care", "licence_number": "LIC-123"},
            User.Role.COMPANY: {"business_name": "Local Mill"},
            User.Role.WORKER: {"skills": "Harvesting", "daily_wage": "500"},
            User.Role.DELIVERY: {"skills": "Two-wheeler"},
            User.Role.VEHICLE: {"business_name": "Farm Transport"},
        }
        for index, (role, extra_fields) in enumerate(role_fields.items()):
            with self.subTest(role=role):
                self.client.logout()
                response = self.client.post(
                    reverse("register", kwargs={"role": role}),
                    registration_data(
                        role,
                        first_name=f"Member{index}",
                        email=f"{role}@example.test",
                        phone=f"+9198765432{index:02}",
                        **extra_fields,
                    ),
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, reverse("verify_otp"))
                code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
                response = self.client.post(reverse("verify_otp"), {"code": code})
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, reverse("account_status"))
                self.assertEqual(self.client.get(reverse("account_status")).status_code, 200)

                response = self.client.post(
                    reverse("login"),
                    {"email": f"{role}@example.test", "password": "StrongPassword123!"},
                )
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.url, reverse("account_status"))
                self.assertEqual(self.client.get(response.url).status_code, 200)

    def test_registration_errors_keep_nonsecret_values_and_show_clear_messages(self):
        User.objects.create_user(email="existing@example.test", password="StrongPassword123!")
        data = registration_data(first_name="Keep this name", email="existing@example.test")
        response = self.client.post(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            data,
        )
        self.assertContains(response, "An account already uses this email.")
        self.assertContains(response, 'value="Keep this name"')
        self.assertContains(response, 'value="existing@example.test"')

        data.update(
            {
                "email": "weak@example.test",
                "password": "weak",
                "password_confirm": "weak",
            }
        )
        response = self.client.post(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            data,
        )
        self.assertContains(response, "at least 10 characters")
        self.assertContains(response, 'value="Keep this name"')
        self.assertFalse(User.objects.filter(email="weak@example.test").exists())

    def test_wrong_and_expired_verification_codes_show_distinct_messages(self):
        wrong_challenge = issue_otp("wrong@example.test", OTPChallenge.Purpose.VERIFY, "127.0.0.1")
        correct_code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        wrong_code = "000000" if correct_code != "000000" else "000001"
        session = self.client.session
        session["pending_verify_email"] = wrong_challenge.email
        session.save()
        response = self.client.post(reverse("verify_otp"), {"code": wrong_code})
        self.assertContains(response, "That code is incorrect.")

        expired_challenge = issue_otp("expired@example.test", OTPChallenge.Purpose.VERIFY, "127.0.0.1")
        expired_challenge.expires_at = timezone.now() - timedelta(seconds=1)
        expired_challenge.save(update_fields=["expires_at"])
        session = self.client.session
        session["pending_verify_email"] = expired_challenge.email
        session.save()
        response = self.client.post(reverse("verify_otp"), {"code": "123456"})
        self.assertContains(response, "That code has expired or was already used.")

    def test_resend_verification_code_works_after_cooldown(self):
        response = self.client.post(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            registration_data(email="resend@example.test"),
        )
        self.assertEqual(response.status_code, 302)
        challenge = OTPChallenge.objects.get(email="resend@example.test")
        challenge.created_at = timezone.now() - timedelta(seconds=61)
        challenge.save(update_fields=["created_at"])

        response = self.client.post(reverse("resend_otp"))
        self.assertRedirects(response, reverse("verify_otp"))
        new_code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        response = self.client.post(reverse("verify_otp"), {"code": new_code})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.get(email="resend@example.test").email_verified)
        self.assertFalse(User.objects.get(email="resend@example.test").is_active)

    def test_email_failure_keeps_pending_account_and_resend_can_recover(self):
        with (
            patch("market.services.send_mail", side_effect=SMTPException("SMTP unavailable")),
            patch("market.services.logger.exception"),
        ):
            response = self.client.post(
                reverse("register", kwargs={"role": User.Role.FARMER}),
                registration_data(email="mail-failure@example.test"),
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("verify_otp"))
        user = User.objects.get(email="mail-failure@example.test")
        self.assertFalse(user.is_active)
        response = self.client.get(reverse("verify_otp"))
        self.assertContains(response, "request another code")

        response = self.client.post(reverse("resend_otp"))
        self.assertRedirects(response, reverse("verify_otp"))
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        response = self.client.post(reverse("verify_otp"), {"code": code})
        self.assertEqual(response.status_code, 302)
        user.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertEqual(user.account_status, User.AccountStatus.PENDING)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend")
    def test_development_console_email_prints_the_one_time_code(self):
        output = StringIO()
        with patch("sys.stdout", output):
            issue_otp("console@example.test", OTPChallenge.Purpose.VERIFY, "127.0.0.1")
        self.assertRegex(output.getvalue(), r"Your verification code is \d{6}")

    @override_settings(DEBUG=False)
    def test_production_otp_delivery_errors_do_not_log_the_code(self):
        with patch("market.services.send_mail", side_effect=SMTPException("SMTP unavailable")) as send:
            with self.assertLogs("market.services", level="ERROR") as captured:
                with self.assertRaises(ServiceError):
                    issue_otp("private@example.test", OTPChallenge.Purpose.VERIFY, "127.0.0.1")
        code = re.search(r"\b(\d{6})\b", send.call_args.args[1]).group(1)
        self.assertNotIn(code, "\n".join(captured.output))

    def test_otp_expires_and_locks_after_five_wrong_attempts(self):
        expired = issue_otp("expired@example.test", OTPChallenge.Purpose.VERIFY, "127.0.0.1")
        expired.expires_at = timezone.now() - timedelta(seconds=1)
        expired.save(update_fields=["expires_at"])
        self.assertFalse(verify_otp(expired.email, expired.purpose, "000000"))

        challenge = issue_otp("locked@example.test", OTPChallenge.Purpose.VERIFY, "127.0.0.1")
        correct_code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        wrong_code = "000000" if correct_code != "000000" else "000001"
        for _ in range(5):
            self.assertFalse(verify_otp(challenge.email, challenge.purpose, wrong_code))
        challenge.refresh_from_db()
        self.assertEqual(challenge.attempts, 5)
        self.assertFalse(verify_otp(challenge.email, challenge.purpose, correct_code))

    def test_otp_resend_cooldown_and_hourly_email_limit(self):
        current = [timezone.now()]
        with patch("market.services.timezone.now", side_effect=lambda: current[0]):
            issue_otp("limited@example.test", OTPChallenge.Purpose.VERIFY, "127.0.0.1")
            with self.assertRaises(ServiceError):
                issue_otp("limited@example.test", OTPChallenge.Purpose.VERIFY, "127.0.0.1")
            for _ in range(4):
                current[0] += timedelta(seconds=61)
                issue_otp("limited@example.test", OTPChallenge.Purpose.VERIFY, "127.0.0.1")
            current[0] += timedelta(seconds=61)
            with self.assertRaises(ServiceError):
                issue_otp("limited@example.test", OTPChallenge.Purpose.VERIFY, "127.0.0.1")

    def test_role_dashboard_and_database_login_rate_limit(self):
        user = User.objects.create_user(
            email="farmer@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            is_active=True,
            email_verified=True,
        )
        self.client.force_login(user)
        response = self.client.get(reverse("role_dashboard", kwargs={"role": "worker"}))
        self.assertEqual(response.status_code, 403)

        self.client.logout()
        LoginAttempt.objects.bulk_create(
            [
                LoginAttempt(email=user.email, ip_address="127.0.0.1", successful=False)
                for _ in range(8)
            ]
        )
        response = self.client.post(
            reverse("login"),
            {"email": user.email, "password": "StrongPassword123!"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.wsgi_request.user.is_authenticated)
        self.assertContains(response, "Invalid email or password")

    def test_password_reset_uses_one_time_code(self):
        user = User.objects.create_user(
            email="reset@example.test",
            password="OriginalPassword123!",
            is_active=True,
            email_verified=True,
        )
        response = self.client.post(reverse("forgot_password"), {"email": user.email})
        self.assertRedirects(response, reverse("reset_password"))
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        wrong_code = "000000" if code != "000000" else "000001"
        response = self.client.post(
            reverse("reset_password"),
            {
                "code": wrong_code,
                "password": "NewStrongPassword123!",
                "password_confirm": "NewStrongPassword123!",
            },
        )
        self.assertContains(response, "That code is incorrect.")
        self.assertContains(response, f'value="{wrong_code}"')

        challenge = OTPChallenge.objects.get(
            email=user.email,
            purpose=OTPChallenge.Purpose.RESET,
        )
        challenge.created_at = timezone.now() - timedelta(seconds=61)
        challenge.save(update_fields=["created_at"])
        response = self.client.post(reverse("resend_password_otp"))
        self.assertEqual(response.status_code, 302)
        new_code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        response = self.client.post(
            reverse("reset_password"),
            {
                "code": new_code,
                "password": "NewStrongPassword123!",
                "password_confirm": "NewStrongPassword123!",
            },
        )
        user.refresh_from_db()
        self.assertRedirects(response, reverse("login"))
        self.assertTrue(user.check_password("NewStrongPassword123!"))

    def test_login_errors_keep_email_and_successful_login_and_logout_redirect(self):
        user = User.objects.create_user(
            email="company@example.test",
            password="StrongPassword123!",
            role=User.Role.COMPANY,
            is_active=True,
            email_verified=True,
        )
        response = self.client.post(
            reverse("login"),
            {"email": user.email, "password": "WrongPassword123!"},
        )
        self.assertContains(response, "Invalid email or password")
        self.assertContains(response, f'value="{user.email}"')

        response = self.client.post(
            reverse("login"),
            {"email": user.email, "password": "StrongPassword123!"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))
        dashboard = self.client.get(response.url)
        self.assertEqual(
            dashboard.url,
            reverse("role_dashboard", kwargs={"role": User.Role.COMPANY}),
        )
        response = self.client.post(reverse("logout"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("home"))
        self.assertFalse(self.client.session.get("_auth_user_id"))

    def test_forgot_password_rejects_bad_email_and_keeps_the_value(self):
        response = self.client.post(
            reverse("forgot_password"),
            {"email": "not-an-email"},
        )
        self.assertContains(response, "Enter a valid email address")
        self.assertContains(response, 'value="not-an-email"')

    def test_admin_role_is_not_available_for_registration(self):
        response = self.client.get(reverse("register", kwargs={"role": User.Role.ADMIN}))
        self.assertEqual(response.status_code, 403)


class SimultaneousDeliveryAcceptanceTests(TransactionTestCase):
    reset_sequences = True

    def test_two_partners_simultaneously_claiming_one_task_have_one_winner(self):
        seller = User.objects.create_user(
            email="concurrent-seller@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            is_active=True,
        )
        buyer = User.objects.create_user(
            email="concurrent-buyer@example.test",
            password="StrongPassword123!",
            role=User.Role.SHOPKEEPER,
            is_active=True,
        )
        listing = Listing.objects.create(
            seller=seller,
            title="Concurrent wheat",
            description="Fresh crop",
            category=Listing.Category.CROPS,
            price=Decimal("10"),
            quantity=Decimal("5"),
            unit="kg",
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        order = create_order(
            listing_id=listing.pk,
            buyer=buyer,
            quantity=Decimal("1"),
            payment_method=Order.PaymentMethod.COD,
        )
        task = DeliveryTask.objects.create(order=order)
        partners = [
            User.objects.create_user(
                email=f"concurrent-delivery-{index}@example.test",
                password="StrongPassword123!",
                role=User.Role.DELIVERY,
                service_area="Ahmedabad",
            )
            for index in range(2)
        ]
        for partner in partners:
            add_approved_delivery_licence(partner)
        clients = []
        for partner in partners:
            client = Client()
            client.force_login(partner)
            clients.append(client)
        barrier = Barrier(2)

        def claim(client):
            close_old_connections()
            barrier.wait(timeout=10)
            response = client.post(reverse("delivery_accept", kwargs={"task_id": task.pk}))
            close_old_connections()
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(claim, clients))

        task.refresh_from_db()
        self.assertEqual(responses, [302, 302])
        self.assertIn(task.partner_id, [partner.pk for partner in partners])
        self.assertEqual(DeliveryTask.objects.filter(pk=task.pk, partner__isnull=False).count(), 1)

    def test_two_sellers_orders_cannot_consume_the_same_last_stock(self):
        seller = User.objects.create_user(
            email="last-stock-seller@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            account_status=User.AccountStatus.APPROVED,
        )
        listing = Listing.objects.create(
            seller=seller,
            title="Last bag",
            description="One bag remaining",
            category=Listing.Category.CROPS,
            price=Decimal("10"),
            quantity=Decimal("1"),
            unit="kg",
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        orders = []
        for index in range(2):
            buyer = User.objects.create_user(
                email=f"last-stock-buyer-{index}@example.test",
                password="StrongPassword123!",
                role=User.Role.SHOPKEEPER,
                account_status=User.AccountStatus.APPROVED,
            )
            orders.append(
                create_order(
                    listing_id=listing.pk,
                    buyer=buyer,
                    quantity=Decimal("1"),
                    payment_method=Order.PaymentMethod.COD,
                )
            )
        clients = []
        for _index in range(2):
            client = Client()
            client.force_login(seller)
            clients.append(client)
        barrier = Barrier(2)

        def accept(client, order):
            close_old_connections()
            barrier.wait(timeout=10)
            response = client.post(
                reverse("order_status", kwargs={"order_id": order.pk}),
                {"status": Order.Status.ACCEPTED},
            )
            close_old_connections()
            return response.status_code

        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = list(executor.map(accept, clients, orders))
        listing.refresh_from_db()
        accepted_orders = Order.objects.filter(status=Order.Status.ACCEPTED)
        self.assertEqual(listing.quantity, Decimal("0.000"))
        self.assertEqual(accepted_orders.count(), 1)
        self.assertEqual(
            StockMovement.objects.filter(
                movement_type=StockMovement.Type.ORDER_ACCEPTED,
            ).count(),
            1,
        )
        self.assertEqual(statuses, [302, 302])


class MarketplaceWorkflowTests(TestCase):
    def setUp(self):
        self.seller = User.objects.create_user(
            email="seller@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            is_active=True,
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
            phone="+919111111111",
        )
        self.buyer = User.objects.create_user(
            email="buyer@example.test",
            password="StrongPassword123!",
            role=User.Role.SHOPKEEPER,
            is_active=True,
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
            phone="+919222222222",
        )
        self.listing = Listing.objects.create(
            seller=self.seller,
            title="Premium wheat",
            description="Fresh crop",
            category=Listing.Category.CROPS,
            price=Decimal("25.50"),
            quantity=Decimal("5"),
            unit="kg",
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )

    def create_listing_area_admin(self, email="area-editor@example.test", district="Ahmedabad"):
        administrator = User.objects.create(
            email=email,
            role=User.Role.AREA_ADMIN,
            is_active=True,
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
        )
        administrator.set_password("StrongPassword123!")
        administrator.save()
        area = ServiceArea.objects.create(district=district)
        AreaAdminAssignment.objects.create(
            administrator=administrator,
            area=area,
            permissions=["listings"],
        )
        return administrator

    def admin_listing_data(self, title="Admin edited wheat", reason="Correcting listing details"):
        return {
            "title": title,
            "description": "Admin-edited description",
            "category": Listing.Category.CROPS,
            "price": "31.25",
            "unit": "kg",
            "district": "Ahmedabad",
            "reason": reason,
        }

    def test_form_and_service_errors_follow_the_active_language(self):
        messages_by_language = {
            "hi": (
                "यह फ़ील्ड भरना ज़रूरी है।",
                "इस भूमिका वाले खाते से बाज़ार में ऑर्डर नहीं किया जा सकता।",
            ),
            "gu": (
                "આ જગ્યા ભરવી જરૂરી છે.",
                "આ ભૂમિકાવાળું ખાતું બજારમાં ઓર્ડર કરી શકતું નથી.",
            ),
        }
        self.buyer.role = User.Role.ADMIN
        for language, (required_message, service_message) in messages_by_language.items():
            with override(language):
                form = RegistrationForm(role=User.Role.FARMER, data={})
                self.assertFalse(form.is_valid())
                self.assertIn(required_message, form.errors.as_text())
                with self.assertRaises(ValidationError) as error:
                    create_order(
                        listing_id=self.listing.pk,
                        buyer=self.buyer,
                        quantity=Decimal("1"),
                        payment_method=Order.PaymentMethod.COD,
                    )
                self.assertEqual(error.exception.messages, [service_message])

    def test_placing_orders_does_not_change_stock_and_acceptance_controls_availability(self):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("3"),
            payment_method=Order.PaymentMethod.COD,
        )
        self.assertEqual(order.total, Decimal("76.50"))
        another_order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("3"),
            payment_method=Order.PaymentMethod.COD,
        )
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("5.000"))
        self.client.force_login(self.seller)
        accepted = self.client.post(
            reverse("order_status", kwargs={"order_id": order.pk}),
            {"status": Order.Status.ACCEPTED},
        )
        self.assertEqual(accepted.status_code, 302)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("2.000"))
        rejected = self.client.post(
            reverse("order_status", kwargs={"order_id": another_order.pk}),
            {"status": Order.Status.ACCEPTED},
            follow=True,
        )
        self.assertEqual(rejected.status_code, 200)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("2.000"))
        self.assertContains(rejected, "There is not enough stock remaining to accept this order.")

    def test_double_acceptance_does_not_decrement_stock_twice(self):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("2"),
            payment_method=Order.PaymentMethod.COD,
        )
        self.client.force_login(self.seller)
        url = reverse("order_status", kwargs={"order_id": order.pk})
        self.client.post(url, {"status": Order.Status.ACCEPTED})
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("3.000"))
        response = self.client.post(url, {"status": Order.Status.ACCEPTED})
        self.assertEqual(response.status_code, 403)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("3.000"))
        self.assertEqual(
            StockMovement.objects.filter(
                order=order,
                movement_type=StockMovement.Type.ORDER_ACCEPTED,
            ).count(),
            1,
        )

    def test_own_listing_is_hidden_from_marketplace(self):
        other_seller = User.objects.create_user(
            email="marketplace-seller@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            is_active=True,
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
        )
        Listing.objects.create(
            seller=other_seller,
            title="Community wheat",
            description="Visible community crop",
            category=Listing.Category.CROPS,
            price=Decimal("10"),
            quantity=Decimal("2"),
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        self.client.force_login(self.seller)
        for url in (reverse("marketplace"), reverse("home")):
            response = self.client.get(url)
            self.assertNotContains(response, self.listing.title)
            self.assertContains(response, "Community wheat")
        response = self.client.post(
            reverse("order_create", kwargs={"listing_id": self.listing.pk}),
            {"quantity": "1", "payment_method": Order.PaymentMethod.COD},
            follow=True,
        )
        self.assertContains(response, "You cannot purchase your own listing.")
        self.assertNotContains(response, "['You cannot purchase your own listing.']")

    def test_my_listings_page_shows_only_the_sellers_listings(self):
        other_seller = User.objects.create_user(
            email="other-seller@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            account_status=User.AccountStatus.APPROVED,
        )
        Listing.objects.create(
            seller=other_seller,
            title="Another farmer's product",
            description="Not mine",
            category=Listing.Category.SEEDS,
            price=Decimal("10"),
            quantity=Decimal("2"),
            district="Ahmedabad",
        )
        self.client.force_login(self.seller)
        response = self.client.get(reverse("my_listings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.listing.title)
        self.assertNotContains(response, "Another farmer's product")
        self.assertContains(
            response,
            reverse("listing_edit", kwargs={"listing_id": self.listing.pk}),
        )

    @patch("market.views.create_listing_media_signature")
    def test_listing_media_signatures_require_approved_seller_and_listing_ownership(self, create_signature):
        create_signature.return_value = {
            "signature": "signed-value",
            "api_key": "public-key",
            "cloud_name": "sample",
            "folder": f"innovatefarm/{self.seller.pk}/listing-media/{self.listing.pk}",
        }
        endpoint = reverse("listing_media_upload_signature")
        self.client.force_login(self.seller)
        response = self.client.post(
            endpoint,
            {"kind": "image", "listing_id": self.listing.pk},
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("api_secret", response.json())
        create_signature.assert_called_once_with(self.seller, "image", self.listing.pk)

        other_listing = Listing.objects.create(
            seller=self.buyer,
            title="Another listing",
            description="Not owned by the seller",
            category=Listing.Category.SEEDS,
            price=Decimal("10"),
            quantity=Decimal("2"),
            district="Ahmedabad",
        )
        response = self.client.post(
            endpoint,
            {"kind": "image", "listing_id": other_listing.pk},
        )
        self.assertEqual(response.status_code, 404)

        self.seller.account_status = User.AccountStatus.PENDING
        self.seller.save(update_fields=["account_status"])
        response = self.client.post(endpoint, {"kind": "image"})
        self.assertRedirects(response, reverse("account_status"), fetch_redirect_response=False)

        self.client.force_login(self.buyer)
        response = self.client.post(endpoint, {"kind": "image"})
        self.assertEqual(response.status_code, 403)

    @override_settings(CLOUDINARY_URL="cloudinary://test:test@sample")
    def test_listing_media_verification_enforces_folder_format_and_size_limits(self):
        public_id = f"innovatefarm/{self.seller.pk}/listing-drafts/photo"
        image = {
            "public_id": public_id,
            "resource_type": "image",
            "type": "upload",
            "format": "webp",
            "bytes": 1024,
            "secure_url": f"https://res.cloudinary.com/sample/image/upload/{public_id}.webp",
            "width": 100,
            "height": 80,
        }
        with (
            patch("market.services.cloudinary.config", return_value=SimpleNamespace(cloud_name="sample")),
            patch("market.services.cloudinary.api.resource", return_value=image) as resource,
        ):
            result = verify_listing_media_assets(
                self.seller,
                [{"public_id": public_id, "secure_url": "https://attacker.invalid/image.jpg"}],
                [],
                f"innovatefarm/{self.seller.pk}/listing-drafts",
            )
        self.assertEqual(result[0]["secure_url"], image["secure_url"])
        resource.assert_called_once_with(public_id, resource_type="image", type="upload")

        oversized = {**image, "bytes": 5 * 1024 * 1024 + 1}
        with (
            patch("market.services.cloudinary.config", return_value=SimpleNamespace(cloud_name="sample")),
            patch("market.services.cloudinary.api.resource", return_value=oversized),
            self.assertRaises(ValidationError),
        ):
            verify_listing_media_assets(
                self.seller,
                [public_id],
                [],
                f"innovatefarm/{self.seller.pk}/listing-drafts",
            )

        six_images = [
            {
                "public_id": f"legacy:{number}",
                "secure_url": f"https://res.cloudinary.com/sample/image/upload/{number}.jpg",
                "resource_type": "image",
            }
            for number in range(6)
        ]
        with self.assertRaises(ValidationError):
            verify_listing_media_assets(
                self.seller,
                [asset["public_id"] for asset in six_images],
                six_images,
                f"innovatefarm/{self.seller.pk}/listing-drafts",
            )
        video_id = f"innovatefarm/{self.seller.pk}/dealer-media/short"
        video_url = f"https://res.cloudinary.com/sample/video/upload/{video_id}.webm"
        video = {
            "public_id": video_id,
            "resource_type": "video",
            "type": "upload",
            "format": "webm",
            "bytes": 50 * 1024 * 1024,
            "secure_url": video_url,
        }
        with (
            patch("market.services.cloudinary.config", return_value=SimpleNamespace(cloud_name="sample")),
            patch("market.services.cloudinary.api.resource", return_value=video),
        ):
            self.assertEqual(
                verify_cloudinary_media_url(
                    self.seller,
                    video_url,
                    "video",
                    f"innovatefarm/{self.seller.pk}/dealer-media",
                ),
                video_url,
            )
        with (
            patch("market.services.cloudinary.config", return_value=SimpleNamespace(cloud_name="sample")),
            patch(
                "market.services.cloudinary.api.resource",
                return_value={**video, "bytes": 50 * 1024 * 1024 + 1},
            ),
            self.assertRaises(ValidationError),
        ):
            verify_cloudinary_media_url(
                self.seller,
                video_url,
                "video",
                f"innovatefarm/{self.seller.pk}/dealer-media",
            )

    @override_settings(CLOUDINARY_URL="cloudinary://test:test@sample")
    @patch("market.services.cloudinary.config", return_value=SimpleNamespace(cloud_name="sample"))
    @patch("market.services.cloudinary.api.resource")
    def test_listing_media_revision_is_private_until_super_admin_approval(
        self, resource, _cloudinary_config
    ):
        public_id = f"innovatefarm/{self.seller.pk}/listing-media/{self.listing.pk}/new-photo"
        secure_url = f"https://res.cloudinary.com/sample/image/upload/{public_id}.jpg"
        resource.return_value = {
            "public_id": public_id,
            "resource_type": "image",
            "type": "upload",
            "format": "jpg",
            "bytes": 4096,
            "secure_url": secure_url,
            "width": 120,
            "height": 90,
        }
        self.listing.image_url = "https://res.cloudinary.com/sample/image/upload/innovatefarm/old/photo.jpg"
        self.listing.save(update_fields=["image_url"])
        self.client.force_login(self.seller)
        response = self.client.post(
            reverse("listing_edit", kwargs={"listing_id": self.listing.pk}),
            {
                "title": "Premium wheat updated",
                "description": "Revised crop description",
                "category": Listing.Category.CROPS,
                "price": "30",
                "unit": "kg",
                "district": "Ahmedabad",
                "media_assets": json.dumps([{"public_id": public_id, "secure_url": "untrusted"}]),
            },
        )
        self.assertRedirects(response, reverse("my_listings"), fetch_redirect_response=False)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.image_url,
                         "https://res.cloudinary.com/sample/image/upload/innovatefarm/old/photo.jpg")
        self.assertEqual(self.listing.pending_changes["media_assets"][0]["secure_url"], secure_url)

        administrator = User.objects.create_superuser(
            email="media-editor-admin@example.test",
            password="StrongPassword123!",
        )
        force_login_admin(self.client, administrator)
        review_url = reverse("super_admin_review", kwargs={"kind": "listing", "object_id": self.listing.pk})
        review_page = self.client.get(review_url)
        self.assertContains(review_page, "Current approved media")
        self.assertContains(review_page, "Proposed media")
        self.client.post(review_url, {"action": "approve"})
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.image_url, secure_url)
        self.assertEqual(self.listing.media_assets[0]["public_id"], public_id)
        self.assertEqual(self.listing.pending_changes, {})

    @override_settings(CLOUDINARY_URL="cloudinary://test:test@sample")
    @patch("market.services.cloudinary.config", return_value=SimpleNamespace(cloud_name="sample"))
    @patch("market.services.cloudinary.api.resource")
    def test_rejected_listing_media_revision_keeps_live_media_unchanged(
        self, resource, _cloudinary_config
    ):
        existing = {
            "public_id": f"innovatefarm/{self.seller.pk}/listing-media/old/photo",
            "secure_url": "https://res.cloudinary.com/sample/image/upload/old/photo.jpg",
            "resource_type": "image",
            "format": "jpg",
            "bytes": 2000,
        }
        self.listing.media_assets = [existing]
        self.listing.image_url = existing["secure_url"]
        self.listing.save(update_fields=["media_assets", "image_url"])
        public_id = f"innovatefarm/{self.seller.pk}/listing-media/{self.listing.pk}/replacement"
        resource.return_value = {
            "public_id": public_id,
            "resource_type": "image",
            "type": "upload",
            "format": "png",
            "bytes": 3000,
            "secure_url": f"https://res.cloudinary.com/sample/image/upload/{public_id}.png",
            "width": 100,
            "height": 80,
        }
        self.client.force_login(self.seller)
        self.client.post(
            reverse("listing_edit", kwargs={"listing_id": self.listing.pk}),
            {
                "title": self.listing.title,
                "description": self.listing.description,
                "category": self.listing.category,
                "price": str(self.listing.price),
                "unit": self.listing.unit,
                "district": self.listing.district,
                "media_assets": json.dumps([existing, {"public_id": public_id}]),
            },
        )
        administrator = User.objects.create_superuser(
            email="media-reject-admin@example.test",
            password="StrongPassword123!",
        )
        force_login_admin(self.client, administrator)
        self.client.post(
            reverse("super_admin_review", kwargs={"kind": "listing", "object_id": self.listing.pk}),
            {"action": "reject", "reason": "Replace the damaged photo."},
        )
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.media_assets, [existing])
        self.assertEqual(self.listing.image_url, existing["secure_url"])
        self.assertEqual(self.listing.review_reason, "Replace the damaged photo.")
        self.assertEqual(self.listing.pending_changes, {})

    def test_listing_edits_wait_for_super_admin_without_changing_stock(self):
        self.client.force_login(self.seller)
        response = self.client.post(
            reverse("listing_edit", kwargs={"listing_id": self.listing.pk}),
            {
                "title": "Premium wheat updated",
                "description": "Revised crop description",
                "category": Listing.Category.CROPS,
                "price": "30",
                "unit": "kg",
                "district": "Ahmedabad",
                "image_url": "",
                "media_type": Listing.MediaType.IMAGE,
            },
        )
        self.assertRedirects(response, reverse("my_listings"), fetch_redirect_response=False)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.title, "Premium wheat")
        self.assertEqual(self.listing.price, Decimal("25.50"))
        self.assertEqual(self.listing.quantity, Decimal("5.000"))
        self.assertEqual(self.listing.pending_changes["title"], "Premium wheat updated")
        self.assertNotIn("quantity", self.listing.pending_changes)
        marketplace = self.client.get(reverse("marketplace"))
        self.assertNotContains(marketplace, "Premium wheat")
        self.assertNotContains(marketplace, "Premium wheat updated")

        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("2"),
            payment_method=Order.PaymentMethod.COD,
        )
        administrator = User.objects.create_superuser(
            email="listing-editor-admin@example.test",
            password="StrongPassword123!",
        )
        force_login_admin(self.client, administrator)
        admin_dashboard = self.client.get(reverse("super_admin_dashboard"))
        self.assertContains(admin_dashboard, "Seller edit awaiting approval")
        review_url = reverse(
            "super_admin_review",
            kwargs={"kind": "listing", "object_id": self.listing.pk},
        )
        review_page = self.client.get(review_url)
        self.assertContains(review_page, "Premium wheat updated")
        self.assertContains(review_page, "Current value")
        self.assertContains(review_page, "Proposed value")
        self.client.post(review_url, {"action": "approve"})

        self.listing.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(order.status, Order.Status.PLACED)
        self.assertEqual(order.listing_title, "Premium wheat")
        self.assertEqual(order.listing_unit_price, Decimal("25.50"))
        self.assertEqual(self.listing.title, "Premium wheat updated")
        self.assertEqual(self.listing.price, Decimal("30.00"))
        self.assertEqual(self.listing.quantity, Decimal("5.000"))
        self.assertEqual(self.listing.status, Listing.Status.APPROVED)
        self.assertEqual(self.listing.pending_changes, {})

    def test_area_admin_can_edit_only_listings_from_assigned_seller_area(self):
        self.seller.district = "Ahmedabad"
        self.seller.save(update_fields=["district"])
        administrator = self.create_listing_area_admin()
        edit_url = reverse("admin_listing_edit", kwargs={"listing_id": self.listing.pk})
        force_login_admin(self.client, administrator)

        self.assertEqual(self.client.get(edit_url).status_code, 200)
        response = self.client.post(edit_url, self.admin_listing_data())

        self.assertRedirects(
            response,
            reverse("area_admin_record_detail", kwargs={
                "kind": "listing",
                "object_id": self.listing.pk,
            }),
            fetch_redirect_response=False,
        )
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.title, "Premium wheat")
        self.assertEqual(self.listing.pending_changes["title"], "Admin edited wheat")
        self.assertEqual(self.listing.pending_reason, "Correcting listing details")
        self.assertEqual(self.listing.pending_actor, administrator)
        self.assertEqual(
            AdminAuditLog.objects.filter(
                target_type="Listing",
                target_id=str(self.listing.pk),
                action="area_admin_listing_revision_requested",
            ).count(),
            1,
        )

        self.seller.district = "Surat"
        self.seller.save(update_fields=["district"])
        self.listing.district = "Ahmedabad"
        self.listing.save(update_fields=["district"])
        self.assertEqual(self.client.get(edit_url).status_code, 404)
        self.assertEqual(self.client.post(edit_url, self.admin_listing_data()).status_code, 404)

    def test_other_roles_cannot_open_admin_listing_edit_url(self):
        edit_url = reverse("admin_listing_edit", kwargs={"listing_id": self.listing.pk})
        self.client.force_login(self.buyer)

        self.assertEqual(self.client.get(edit_url).status_code, 403)
        self.assertEqual(self.client.post(edit_url, self.admin_listing_data()).status_code, 403)

    @patch("market.views.create_listing_media_signature")
    def test_area_admin_media_signature_requires_assigned_area_and_listing_owner(
        self,
        create_signature,
    ):
        self.seller.district = "Ahmedabad"
        self.seller.save(update_fields=["district"])
        VerificationDocument.objects.create(
            user=self.seller,
            kind=VerificationDocument.Kind.LAND_RECORD,
            public_id="innovatefarm/test/land-record",
            resource_type="raw",
            file_format="pdf",
            status=VerificationDocument.Status.VERIFIED,
        )
        area_admin = self.create_listing_area_admin()
        create_signature.return_value = {"signature": "signed", "folder": "expected"}
        endpoint = reverse("listing_media_upload_signature")
        force_login_admin(self.client, area_admin)

        response = self.client.post(
            endpoint,
            {"kind": "image", "listing_id": self.listing.pk},
        )

        self.assertEqual(response.status_code, 200)
        create_signature.assert_called_once_with(
            self.seller,
            "image",
            self.listing.pk,
        )
        other_listing = Listing.objects.create(
            seller=self.buyer,
            title="Another seller's listing",
            description="Not owned by the area",
            category=Listing.Category.SEEDS,
            price=Decimal("10"),
            quantity=Decimal("2"),
            district="Ahmedabad",
        )
        self.assertEqual(
            self.client.post(
                endpoint,
                {"kind": "image", "listing_id": other_listing.pk},
            ).status_code,
            404,
        )

        self.seller.district = "Surat"
        self.seller.save(update_fields=["district"])
        self.assertEqual(
            self.client.post(
                endpoint,
                {"kind": "image", "listing_id": self.listing.pk},
            ).status_code,
            404,
        )

    def test_super_admin_edit_is_immediate_requires_reason_and_keeps_order_snapshot(self):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("1"),
            payment_method=Order.PaymentMethod.COD,
        )
        administrator = User.objects.create_superuser(
            email="immediate-listing-admin@example.test",
            password="StrongPassword123!",
        )
        force_login_admin(self.client, administrator)
        edit_url = reverse("admin_listing_edit", kwargs={"listing_id": self.listing.pk})

        missing_reason = self.client.post(
            edit_url,
            self.admin_listing_data(reason=""),
        )
        self.assertEqual(missing_reason.status_code, 200)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.title, "Premium wheat")

        response = self.client.post(edit_url, self.admin_listing_data())

        self.assertRedirects(
            response,
            reverse("super_admin_review", kwargs={
                "kind": "listing",
                "object_id": self.listing.pk,
            }),
            fetch_redirect_response=False,
        )
        self.listing.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.listing.title, "Admin edited wheat")
        self.assertEqual(self.listing.price, Decimal("31.25"))
        self.assertEqual(self.listing.quantity, Decimal("5.000"))
        self.assertEqual(self.listing.pending_changes, {})
        self.assertEqual(order.listing_title, "Premium wheat")
        self.assertEqual(order.listing_unit_price, Decimal("25.50"))
        self.assertTrue(
            AdminAuditLog.objects.filter(
                actor=administrator,
                target_type="Listing",
                target_id=str(self.listing.pk),
                action="super_admin_listing_edited",
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.seller,
                message__icontains="Correcting listing details",
            ).exists()
        )

    def test_area_admin_revision_approval_and_rejection_are_audited_and_notified(self):
        self.seller.district = "Ahmedabad"
        self.seller.save(update_fields=["district"])
        area_admin = self.create_listing_area_admin()
        force_login_admin(self.client, area_admin)
        edit_url = reverse("admin_listing_edit", kwargs={"listing_id": self.listing.pk})
        self.client.post(edit_url, self.admin_listing_data())
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.seller,
                message__icontains="Correcting listing details",
            ).exists()
        )

        super_admin = User.objects.create_superuser(
            email="revision-decision-admin@example.test",
            password="StrongPassword123!",
        )
        force_login_admin(self.client, super_admin)
        review_url = reverse(
            "super_admin_review",
            kwargs={"kind": "listing", "object_id": self.listing.pk},
        )
        review_page = self.client.get(review_url)
        self.assertContains(review_page, "Correcting listing details")
        self.assertContains(review_page, "Admin edited wheat")
        self.client.post(review_url, {"action": "approve"})

        self.listing.refresh_from_db()
        self.assertEqual(self.listing.title, "Admin edited wheat")
        self.assertEqual(self.listing.pending_changes, {})
        self.assertTrue(
            AdminAuditLog.objects.filter(
                actor=super_admin,
                target_type="Listing",
                target_id=str(self.listing.pk),
                action="listing_revision_approved",
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.seller,
                message__icontains="approved",
            ).exists()
        )

        force_login_admin(self.client, area_admin)
        self.client.post(
            edit_url,
            self.admin_listing_data("Rejected title", "Second requested edit"),
        )
        force_login_admin(self.client, super_admin)
        missing_reason = self.client.post(review_url, {"action": "reject"})
        self.assertContains(missing_reason, "A reason is required for this decision.")
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.pending_changes["title"], "Rejected title")
        self.client.post(
            review_url,
            {"action": "reject", "reason": "Please verify the price."},
        )
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.title, "Admin edited wheat")
        self.assertEqual(self.listing.pending_changes, {})
        self.assertTrue(
            AdminAuditLog.objects.filter(
                target_type="Listing",
                target_id=str(self.listing.pk),
                action="listing_revision_rejected",
                details__reason="Please verify the price.",
            ).exists()
        )
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.seller,
                message__icontains="rejected",
            ).exists()
        )

    def test_admin_cannot_approve_own_listing_revision_and_duplicate_approval_is_blocked(self):
        self.seller.district = "Ahmedabad"
        self.seller.save(update_fields=["district"])
        area_admin = self.create_listing_area_admin()
        super_admin = User.objects.create_superuser(
            email="duplicate-decision-admin@example.test",
            password="StrongPassword123!",
        )
        force_login_admin(self.client, super_admin)

        own_listing = Listing.objects.create(
            seller=super_admin,
            title="Admin-owned listing",
            description="Self-approval test",
            category=Listing.Category.CROPS,
            price=Decimal("10"),
            quantity=Decimal("1"),
            unit="kg",
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
            pending_changes={"title": "Changed by its admin owner"},
            pending_reason="Own revision",
            pending_actor=area_admin,
        )
        own_review_url = reverse(
            "super_admin_review",
            kwargs={"kind": "listing", "object_id": own_listing.pk},
        )
        self.assertEqual(
            self.client.post(own_review_url, {"action": "approve"}).status_code,
            302,
        )
        self.assertTrue(
            AdminAuditLog.objects.filter(
                actor=super_admin,
                action="listing_revision_self_approval_blocked",
                target_id=str(own_listing.pk),
            ).exists()
        )

        force_login_admin(self.client, area_admin)
        self.client.post(
            reverse("admin_listing_edit", kwargs={"listing_id": self.listing.pk}),
            self.admin_listing_data(),
        )
        force_login_admin(self.client, super_admin)
        review_url = reverse(
            "super_admin_review",
            kwargs={"kind": "listing", "object_id": self.listing.pk},
        )
        self.client.post(review_url, {"action": "approve"})
        second_decision = self.client.post(review_url, {"action": "approve"})
        self.assertEqual(second_decision.status_code, 200)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.title, "Admin edited wheat")
        self.assertEqual(
            AdminAuditLog.objects.filter(
                action="listing_revision_approved",
                target_id=str(self.listing.pk),
            ).count(),
            1,
        )

    def test_admin_edit_cannot_replace_existing_seller_pending_revision(self):
        self.seller.district = "Ahmedabad"
        self.seller.save(update_fields=["district"])
        self.client.force_login(self.seller)
        self.client.post(
            reverse("listing_edit", kwargs={"listing_id": self.listing.pk}),
            {
                "title": "Seller pending title",
                "description": "Seller pending description",
                "category": Listing.Category.CROPS,
                "price": "29",
                "unit": "kg",
                "district": "Ahmedabad",
            },
        )
        administrator = self.create_listing_area_admin()
        force_login_admin(self.client, administrator)
        edit_url = reverse("admin_listing_edit", kwargs={"listing_id": self.listing.pk})

        response = self.client.get(edit_url)

        self.assertRedirects(
            response,
            reverse("area_admin_record_detail", kwargs={
                "kind": "listing",
                "object_id": self.listing.pk,
            }),
            fetch_redirect_response=False,
        )
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.pending_changes["title"], "Seller pending title")
        self.assertEqual(self.listing.pending_actor, self.seller)

    def test_rejected_listing_edit_keeps_approved_listing_unchanged(self):
        self.client.force_login(self.seller)
        self.client.post(
            reverse("listing_edit", kwargs={"listing_id": self.listing.pk}),
            {
                "title": "Rejected title",
                "description": "Unapproved description",
                "category": Listing.Category.CROPS,
                "price": "99",
                "unit": "kg",
                "district": "Ahmedabad",
                "image_url": "",
                "media_type": Listing.MediaType.IMAGE,
            },
        )
        administrator = User.objects.create_superuser(
            email="listing-reject-admin@example.test",
            password="StrongPassword123!",
        )
        force_login_admin(self.client, administrator)
        self.client.post(
            reverse(
                "super_admin_review",
                kwargs={"kind": "listing", "object_id": self.listing.pk},
            ),
            {"action": "reject", "reason": "Please correct the product details."},
        )
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.title, "Premium wheat")
        self.assertEqual(self.listing.price, Decimal("25.50"))
        self.assertEqual(self.listing.quantity, Decimal("5.000"))
        self.assertEqual(self.listing.status, Listing.Status.APPROVED)
        self.assertEqual(self.listing.review_reason, "Please correct the product details.")
        self.assertEqual(self.listing.pending_changes, {})

    def test_buyer_cancelling_accepted_order_restores_stock_once(self):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("2"),
            payment_method=Order.PaymentMethod.COD,
        )
        self.client.force_login(self.seller)
        self.client.post(
            reverse("order_status", kwargs={"order_id": order.pk}),
            {"status": Order.Status.ACCEPTED},
        )
        self.client.force_login(self.buyer)
        response = self.client.post(
            reverse("order_status", kwargs={"order_id": order.pk}),
            {"status": Order.Status.CANCELLED},
        )
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.listing.refresh_from_db()
        self.assertEqual(order.status, Order.Status.CANCELLED)
        self.assertEqual(self.listing.quantity, Decimal("5.000"))
        self.assertEqual(
            StockMovement.objects.filter(
                order=order,
                movement_type=StockMovement.Type.ORDER_ACCEPTED,
            ).count(),
            1,
        )
        self.assertEqual(
            StockMovement.objects.filter(
                order=order,
                movement_type=StockMovement.Type.ORDER_CANCELLED,
            ).count(),
            1,
        )
        self.client.post(
            reverse("order_status", kwargs={"order_id": order.pk}),
            {"status": Order.Status.CANCELLED},
        )
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("5.000"))

    def test_seller_can_cancel_accepted_order_and_restore_stock(self):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("2"),
            payment_method=Order.PaymentMethod.COD,
        )
        self.client.force_login(self.seller)
        url = reverse("order_status", kwargs={"order_id": order.pk})
        self.client.post(url, {"status": Order.Status.ACCEPTED})
        response = self.client.post(url, {"status": Order.Status.CANCELLED})
        self.assertEqual(response.status_code, 302)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("5.000"))
        self.assertTrue(
            StockMovement.objects.filter(
                order=order,
                movement_type=StockMovement.Type.ORDER_CANCELLED,
            ).exists()
        )

    def test_super_admin_can_cancel_order_and_audit_stock_restoration(self):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("2"),
            payment_method=Order.PaymentMethod.COD,
        )
        self.client.force_login(self.seller)
        self.client.post(
            reverse("order_status", kwargs={"order_id": order.pk}),
            {"status": Order.Status.ACCEPTED},
        )
        administrator = User.objects.create_superuser(
            email="order-admin@example.test",
            password="StrongPassword123!",
        )
        force_login_admin(self.client, administrator)
        response = self.client.post(
            reverse("super_admin_order_cancel", kwargs={"order_id": order.pk}),
            {"reason": "Seller requested cancellation"},
        )
        self.assertEqual(response.status_code, 302)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("5.000"))
        audit = AdminAuditLog.objects.get(
            actor=administrator,
            action="order_cancelled",
            target_id=str(order.pk),
        )
        self.assertEqual(audit.details["reason"], "Seller requested cancellation")

    def test_legacy_pre_reserved_placed_order_is_not_deducted_twice(self):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("2"),
            payment_method=Order.PaymentMethod.COD,
        )
        order.inventory_pre_reserved = True
        order.save(update_fields=["inventory_pre_reserved"])
        self.listing.quantity = Decimal("3")
        self.listing.save(update_fields=["quantity"])
        self.client.force_login(self.seller)
        self.client.post(
            reverse("order_status", kwargs={"order_id": order.pk}),
            {"status": Order.Status.ACCEPTED},
        )
        self.listing.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("3.000"))
        self.assertFalse(order.inventory_pre_reserved)
        self.client.force_login(self.buyer)
        self.client.post(
            reverse("order_status", kwargs={"order_id": order.pk}),
            {"status": Order.Status.CANCELLED},
        )
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("5.000"))

    def test_seller_stock_adjustment_requires_reason_and_is_audited(self):
        self.client.force_login(self.seller)
        response = self.client.post(
            reverse("listing_stock_adjust", kwargs={"listing_id": self.listing.pk}),
            {"quantity": "3", "reason": "Restocked from the farm"},
        )
        self.assertEqual(response.status_code, 302)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("8.000"))
        movement = StockMovement.objects.get(
            listing=self.listing,
            movement_type=StockMovement.Type.ADJUSTMENT,
        )
        self.assertEqual(movement.quantity, Decimal("3"))
        self.assertEqual(movement.reason, "Restocked from the farm")
        audit = AdminAuditLog.objects.get(action="seller_stock_adjusted")
        self.assertEqual(audit.actor, self.seller)
        self.assertEqual(audit.details["reason"], "Restocked from the farm")

    @patch("market.views.initiate_order_refund")
    def test_paid_accepted_cancellation_keeps_refund_pending_until_webhook(self, initiate_refund):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("2"),
            payment_method=Order.PaymentMethod.RAZORPAY,
        )
        self.client.force_login(self.seller)
        self.client.post(
            reverse("order_status", kwargs={"order_id": order.pk}),
            {"status": Order.Status.ACCEPTED},
        )
        payment = Payment.objects.create(
            order=order,
            gateway_order_id="cancel-order-gateway",
            gateway_payment_id="cancel-payment-gateway",
            amount=order.total,
            status=Payment.Status.PAID,
        )
        self.client.force_login(self.buyer)
        response = self.client.post(
            reverse("order_status", kwargs={"order_id": order.pk}),
            {"status": Order.Status.CANCELLED},
        )
        self.assertEqual(response.status_code, 302)
        initiate_refund.assert_called_once()
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.REFUND_PENDING)
        self.assertEqual(payment.refund.status, OrderRefund.Status.PENDING)
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("5.000"))

        process_razorpay_webhook(
            {
                "event_id": "refund-event-1",
                "event": "refund.processed",
                "payload": {
                    "refund": {
                        "entity": {
                            "id": "refund-gateway-1",
                            "payment_id": "cancel-payment-gateway",
                        }
                    }
                },
            }
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.REFUNDED)
        self.assertEqual(payment.refund.status, OrderRefund.Status.PROCESSED)
        self.assertEqual(
            PaymentWebhookEvent.objects.filter(event_id="refund-event-1").count(),
            1,
        )

    def test_new_listings_are_private_until_moderated(self):
        self.client.force_login(self.seller)
        response = self.client.post(
            reverse("listing_create"),
            {
                "title": "Pending cotton",
                "description": "Fresh local cotton.",
                "category": Listing.Category.CROPS,
                "price": "30",
                "quantity": "10",
                "unit": "kg",
                "district": "Ahmedabad",
                "image_url": "",
                "media_type": Listing.MediaType.IMAGE,
            },
        )
        self.assertRedirects(response, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(
            self.client.get(reverse("dashboard")).url,
            reverse("role_dashboard", kwargs={"role": "farmer"}),
        )
        pending_listing = Listing.objects.get(title="Pending cotton")
        self.assertEqual(pending_listing.status, Listing.Status.PENDING)
        self.assertFalse(pending_listing.active)
        self.assertNotContains(self.client.get(reverse("marketplace")), "Pending cotton")

        with self.assertRaises(ValidationError):
            create_order(
                listing_id=pending_listing.pk,
                buyer=self.buyer,
                quantity=Decimal("1"),
                payment_method=Order.PaymentMethod.COD,
            )
        with self.assertRaises(ValidationError):
            create_order(
                listing_id=self.listing.pk,
                buyer=self.buyer,
                quantity=Decimal("0.0001"),
                payment_method=Order.PaymentMethod.COD,
            )
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("5.000"))

    def test_own_listing_purchase_is_rejected(self):
        with self.assertRaises(ValidationError):
            create_order(
                listing_id=self.listing.pk,
                buyer=self.seller,
                quantity=Decimal("1"),
                payment_method=Order.PaymentMethod.COD,
            )
        self.listing.refresh_from_db()
        self.assertEqual(self.listing.quantity, Decimal("5.000"))

    def test_unverified_pharmacy_listing_cannot_be_seen_or_ordered(self):
        pharmacist = User.objects.create_user(
            email="pharmacy@example.test",
            password="StrongPassword123!",
            role=User.Role.PHARMA,
            is_active=True,
        )
        medicine = Listing.objects.create(
            seller=pharmacist,
            title="Restricted crop-care product",
            description="Needs licence verification.",
            category=Listing.Category.CROP_CARE,
            price=Decimal("100"),
            quantity=Decimal("10"),
            unit="pack",
            district="Ahmedabad",
        )
        response = self.client.get(reverse("marketplace"))
        self.assertNotContains(response, medicine.title)
        with self.assertRaises(ValidationError):
            create_order(
                listing_id=medicine.pk,
                buyer=self.buyer,
                quantity=Decimal("1"),
                payment_method=Order.PaymentMethod.COD,
            )

    def test_reviews_are_allowed_only_after_delivery(self):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("1"),
            payment_method=Order.PaymentMethod.COD,
        )
        self.client.force_login(self.buyer)
        response = self.client.post(
            reverse("review_create", kwargs={"order_id": order.pk}),
            {"rating": "5", "comment": "Good crop."},
        )
        self.assertEqual(response.status_code, 404)
        order.status = Order.Status.DELIVERED
        order.save(update_fields=["status"])
        response = self.client.post(
            reverse("review_create", kwargs={"order_id": order.pk}),
            {"rating": "5", "comment": "Good crop."},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Review.objects.get(order=order).rating, 5)

    def test_order_phone_details_are_hidden_until_seller_accepts(self):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("1"),
            payment_method=Order.PaymentMethod.COD,
        )
        self.client.force_login(self.buyer)
        response = self.client.get(reverse("role_dashboard", kwargs={"role": "shopkeeper"}))
        self.assertNotContains(response, self.seller.phone)
        self.client.force_login(self.seller)
        self.client.post(
            reverse("order_status", kwargs={"order_id": order.pk}),
            {"status": Order.Status.ACCEPTED},
        )
        self.client.force_login(self.buyer)
        response = self.client.get(reverse("role_dashboard", kwargs={"role": "shopkeeper"}))
        self.assertContains(response, self.seller.phone)

    def test_delivery_task_is_claimed_by_only_one_partner(self):
        order = create_order(
            listing_id=self.listing.pk,
            buyer=self.buyer,
            quantity=Decimal("1"),
            payment_method=Order.PaymentMethod.COD,
        )
        order.status = Order.Status.READY
        order.save(update_fields=["status"])
        task = DeliveryTask.objects.create(order=order)
        first = User.objects.create_user(
            email="delivery1@example.test", password="StrongPassword123!", role=User.Role.DELIVERY,
            service_area="Ahmedabad",
        )
        second = User.objects.create_user(
            email="delivery2@example.test", password="StrongPassword123!", role=User.Role.DELIVERY,
            service_area="Ahmedabad",
        )
        add_approved_delivery_licence(first)
        add_approved_delivery_licence(second)
        self.client.force_login(first)
        self.client.post(reverse("delivery_accept", kwargs={"task_id": task.pk}))
        self.client.force_login(second)
        self.client.post(reverse("delivery_accept", kwargs={"task_id": task.pk}))
        task.refresh_from_db()
        self.assertEqual(task.partner_id, first.pk)
        self.assertEqual(task.status, DeliveryTask.Status.ACCEPTED)

    def test_delivery_partner_cannot_accept_two_active_tasks(self):
        partner = User.objects.create_user(
            email="single-active-delivery@example.test",
            password="StrongPassword123!",
            role=User.Role.DELIVERY,
            service_area="Ahmedabad",
        )
        add_approved_delivery_licence(partner)
        tasks = []
        for index in range(2):
            order = create_order(
                listing_id=self.listing.pk,
                buyer=self.buyer,
                quantity=Decimal("1"),
                payment_method=Order.PaymentMethod.COD,
            )
            order.status = Order.Status.READY
            order.save(update_fields=["status"])
            tasks.append(DeliveryTask.objects.create(order=order))
        self.client.force_login(partner)
        self.client.post(reverse("delivery_accept", kwargs={"task_id": tasks[0].pk}))
        self.client.post(reverse("delivery_accept", kwargs={"task_id": tasks[1].pk}))
        for task in tasks:
            task.refresh_from_db()
        self.assertEqual(tasks[0].partner_id, partner.pk)
        self.assertEqual(tasks[0].status, DeliveryTask.Status.ACCEPTED)
        self.assertIsNone(tasks[1].partner_id)
        self.assertEqual(tasks[1].status, DeliveryTask.Status.OPEN)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                DeliveryTask.objects.filter(pk=tasks[1].pk).update(
                    partner=partner,
                    status=DeliveryTask.Status.ACCEPTED,
                )

    def test_booking_approval_rejects_overlapping_vehicle_reservation(self):
        owner = User.objects.create_user(
            email="owner@example.test", password="StrongPassword123!", role=User.Role.VEHICLE
        )
        vehicle = Vehicle.objects.create(
            owner=owner,
            vehicle_type="Truck",
            registration_number="GJ01TEST",
            capacity_kg=Decimal("1000"),
            rate_per_km=Decimal("10"),
            district="Ahmedabad",
            insurance_expiry=timezone.localdate() + timedelta(days=365),
            puc_expiry=timezone.localdate() + timedelta(days=365),
        )
        for kind, expiry in (
            (VerificationDocument.Kind.VEHICLE_RC, None),
            (VerificationDocument.Kind.VEHICLE_INSURANCE, timezone.localdate() + timedelta(days=365)),
            (VerificationDocument.Kind.VEHICLE_PUC, timezone.localdate() + timedelta(days=365)),
        ):
            VerificationDocument.objects.create(
                user=owner,
                kind=kind,
                public_id=f"private/{owner.pk}/{kind}",
                resource_type="raw",
                file_format="pdf",
                status=VerificationDocument.Status.VERIFIED,
                expires_on=expiry,
            )
        start = timezone.now() + timedelta(days=2)
        first = VehicleBooking.objects.create(
            vehicle=vehicle,
            requester=self.buyer,
            pickup_at=start,
            duration_hours=Decimal("2"),
            pickup_district="Ahmedabad",
            destination="Market",
            distance_km=Decimal("10"),
            estimated_total=Decimal("100"),
        )
        second = VehicleBooking.objects.create(
            vehicle=vehicle,
            requester=self.seller,
            pickup_at=start + timedelta(hours=1),
            duration_hours=Decimal("1"),
            pickup_district="Ahmedabad",
            destination="Farm",
            distance_km=Decimal("5"),
            estimated_total=Decimal("50"),
        )
        approve_vehicle_booking(first)
        with self.assertRaises(ValidationError):
            approve_vehicle_booking(second)

    def test_bulk_offer_selection_creates_order_and_releases_contact(self):
        company = User.objects.create_user(
            email="mill@example.test",
            password="StrongPassword123!",
            role=User.Role.COMPANY,
            is_active=True,
            phone="+919333333333",
        )
        requirement = BulkRequirement.objects.create(
            company=company,
            title="Wheat for mill",
            description="Need clean wheat.",
            category=Listing.Category.CROPS,
            quantity=Decimal("100"),
            unit="kg",
            district="Ahmedabad",
            target_price=Decimal("30"),
            closes_on=timezone.localdate() + timedelta(days=5),
        )
        self.client.force_login(self.seller)
        response = self.client.post(
            reverse("bulk_offer_create", kwargs={"requirement_id": requirement.pk}),
            {"quantity": "20", "unit_price": "29", "message": "Ready this week."},
        )
        self.assertEqual(response.status_code, 302)
        offer = FarmerOffer.objects.get(requirement=requirement, farmer=self.seller)
        self.client.force_login(company)
        self.client.post(reverse("bulk_offer_select", kwargs={"offer_id": offer.pk}))
        bulk_order = BulkOrder.objects.get(offer=offer)
        self.assertEqual(bulk_order.status, BulkOrder.Status.ACCEPTED)
        self.client.force_login(self.seller)
        response = self.client.get(reverse("role_dashboard", kwargs={"role": "farmer"}))
        self.assertContains(response, company.phone)
        self.client.post(
            reverse("bulk_order_status", kwargs={"bulk_order_id": bulk_order.pk}),
            {"status": BulkOrder.Status.READY},
        )
        self.client.force_login(company)
        self.client.post(
            reverse("bulk_order_status", kwargs={"bulk_order_id": bulk_order.pk}),
            {"status": BulkOrder.Status.DELIVERED},
        )
        bulk_order.refresh_from_db()
        self.assertEqual(bulk_order.status, BulkOrder.Status.DELIVERED)


class DocumentGateTests(TestCase):
    def make_user(self, role, email, **overrides):
        values = {
            "email": email,
            "password": "StrongPassword123!",
            "role": role,
            "is_active": True,
            "email_verified": True,
            "account_status": User.AccountStatus.APPROVED,
        }
        values.update(overrides)
        return User.objects.create_user(**values)

    def add_document(self, user, kind, *, status=VerificationDocument.Status.VERIFIED, expires_on=None, brand_name=""):
        return VerificationDocument.objects.create(
            user=user,
            kind=kind,
            brand_name=brand_name,
            public_id=f"private/{user.pk}/{kind}/{brand_name or 'account'}",
            resource_type="raw",
            file_format="pdf",
            status=status,
            expires_on=expires_on,
        )

    def test_roles_without_required_documents_can_list_and_role_documents_are_status_checked(self):
        farmer = self.make_user(User.Role.FARMER, "farmer-docs@example.test")
        shopkeeper = self.make_user(User.Role.SHOPKEEPER, "shop-docs@example.test")
        self.assertTrue(has_required_documents(farmer))
        self.assertEqual(document_gate_for(shopkeeper)[0]["state"], "Missing")

        pending = self.add_document(
            shopkeeper,
            VerificationDocument.Kind.SHOP_LICENCE,
            status=VerificationDocument.Status.PENDING,
        )
        self.assertEqual(document_gate_for(shopkeeper)[0]["state"], "Pending Super Admin approval")
        pending.status = VerificationDocument.Status.VERIFIED
        pending.expires_on = timezone.localdate() - timedelta(days=1)
        pending.save(update_fields=["status", "expires_on"])
        self.assertEqual(document_gate_for(shopkeeper)[0]["state"], "Expired")
        pending.expires_on = None
        pending.save(update_fields=["expires_on"])
        self.assertTrue(has_required_documents(shopkeeper))

    def test_missing_documents_block_get_and_post_for_all_listing_types(self):
        routes = (
            (User.Role.SHOPKEEPER, "shop-create@example.test", "listing_create", {}),
            (User.Role.VEHICLE, "vehicle-create@example.test", "vehicle_create", {}),
            (User.Role.TRACTOR_DEALER, "tractor-create@example.test",
             "tractor_listing_create", {"dealer_brands": "Mahindra"}),
            (User.Role.EQUIPMENT_DEALER, "equipment-create@example.test", "equipment_listing_create", {}),
            (User.Role.LAB_OWNER, "lab-create@example.test", "lab_test_create", {}),
        )
        for role, email, route_name, overrides in routes:
            with self.subTest(role=role):
                user = self.make_user(role, email, **overrides)
                self.client.force_login(user)
                for method in (self.client.get, self.client.post):
                    response = method(reverse(route_name), {}
                                      ) if method == self.client.post else method(reverse(route_name))
                    self.assertRedirects(response, reverse("account_documents"), fetch_redirect_response=False)
                self.client.logout()
        self.assertFalse(Listing.objects.filter(title__startswith="Bypass").exists())
        self.assertFalse(Vehicle.objects.filter(vehicle_type="Bypass").exists())
        self.assertFalse(TractorListing.objects.filter(model_name="Bypass").exists())
        self.assertFalse(EquipmentListing.objects.filter(model_name="Bypass").exists())
        self.assertFalse(LabTest.objects.filter(name="Bypass").exists())

    def test_expired_seller_document_hides_product_and_blocks_direct_order(self):
        seller = self.make_user(User.Role.SHOPKEEPER, "seller-gated@example.test")
        buyer = self.make_user(User.Role.FARMER, "buyer-gated@example.test")
        self.add_document(
            seller,
            VerificationDocument.Kind.SHOP_LICENCE,
            expires_on=timezone.localdate() - timedelta(days=1),
        )
        listing = Listing.objects.create(
            seller=seller,
            title="Gated seeds",
            description="Approved stock",
            category=Listing.Category.SEEDS,
            price=Decimal("10"),
            quantity=Decimal("5"),
            unit="kg",
            district="Ahmedabad",
            active=True,
            status=Listing.Status.APPROVED,
        )
        self.assertNotContains(self.client.get(reverse("marketplace")), listing.title)
        self.client.force_login(buyer)
        response = self.client.post(
            reverse("order_create", args=[listing.pk]),
            {"quantity": "1", "payment_method": Order.PaymentMethod.COD},
        )
        self.assertRedirects(response, reverse("marketplace"), fetch_redirect_response=False)
        self.assertFalse(Order.objects.filter(listing=listing).exists())
        listing.refresh_from_db()
        self.assertEqual(listing.quantity, Decimal("5.000"))

    def test_super_admin_cannot_publish_listing_without_current_documents(self):
        seller = self.make_user(User.Role.SHOPKEEPER, "pending-docs@example.test")
        self.add_document(
            seller,
            VerificationDocument.Kind.SHOP_LICENCE,
            status=VerificationDocument.Status.PENDING,
        )
        listing = Listing.objects.create(
            seller=seller,
            title="Awaiting document approval",
            description="Private until reviewed",
            category=Listing.Category.SEEDS,
            price=Decimal("10"),
            quantity=Decimal("5"),
            district="Ahmedabad",
            status=Listing.Status.PENDING,
            active=False,
        )
        administrator = User.objects.create_superuser(
            email="document-reviewer@example.test",
            password="StrongPassword123!",
        )
        self.client.force_login(administrator)
        session = self.client.session
        session["admin_otp_verified"] = True
        session.save()
        response = self.client.post(
            reverse("super_admin_review", kwargs={"kind": "listing", "object_id": listing.pk}),
            {"action": "approve", "expected_status": Listing.Status.PENDING},
        )
        self.assertEqual(response.status_code, 403)
        listing.refresh_from_db()
        self.assertEqual(listing.status, Listing.Status.PENDING)
        self.assertFalse(listing.active)

    def test_super_admin_can_revoke_document_and_hide_approved_product(self):
        seller = self.make_user(User.Role.SHOPKEEPER, "revoked-docs@example.test")
        document = self.add_document(seller, VerificationDocument.Kind.SHOP_LICENCE)
        listing = Listing.objects.create(
            seller=seller,
            title="Product hidden after revocation",
            description="Previously approved product",
            category=Listing.Category.SEEDS,
            price=Decimal("10"),
            quantity=Decimal("5"),
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        administrator = User.objects.create_superuser(
            email="document-revoker@example.test",
            password="StrongPassword123!",
        )
        self.client.force_login(administrator)
        session = self.client.session
        session["admin_otp_verified"] = True
        session.save()
        review_url = reverse(
            "super_admin_review",
            kwargs={"kind": "document", "object_id": document.pk},
        )
        self.assertContains(self.client.get(review_url), "Revoke approval")
        response = self.client.post(
            review_url,
            {"action": "revoke", "reason": "Licence information is no longer valid."},
        )
        self.assertRedirects(response, reverse("super_admin_dashboard"))
        document.refresh_from_db()
        listing.refresh_from_db()
        self.assertEqual(document.status, VerificationDocument.Status.REJECTED)
        self.assertEqual(document.review_note, "Licence information is no longer valid.")
        self.assertTrue(listing.active)
        self.assertNotContains(self.client.get(reverse("marketplace")), listing.title)
        with self.assertRaises(ValidationError):
            create_order(
                listing_id=listing.pk,
                buyer=self.make_user(User.Role.FARMER, "revocation-buyer@example.test"),
                quantity=Decimal("1"),
                payment_method=Order.PaymentMethod.COD,
            )

    def test_owner_dashboard_shows_listing_rejection_reason(self):
        farmer = self.make_user(User.Role.FARMER, "listing-owner@example.test")
        listing = Listing.objects.create(
            seller=farmer,
            title="Rejected harvest listing",
            description="Updated copy",
            category=Listing.Category.CROPS,
            price=Decimal("20"),
            quantity=Decimal("4"),
            district="Ahmedabad",
            status=Listing.Status.REJECTED,
            review_reason="Add a clearer harvest date.",
        )
        self.client.force_login(farmer)
        response = self.client.get(reverse("role_dashboard", kwargs={"role": "farmer"}))
        self.assertContains(response, listing.get_status_display())
        self.assertContains(response, "Add a clearer harvest date.")


class PageRenderingTests(TestCase):
    def test_google_site_verification_file_is_served_at_the_domain_root(self):
        response = self.client.get("/googlecba984f0cdc3e19e.html")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.content.decode(),
            "google-site-verification: googlecba984f0cdc3e19e.html",
        )
        self.assertEqual(response["Content-Type"], "text/html; charset=utf-8")

    def test_homepage_renders_with_no_listings(self):
        self.assertFalse(Listing.objects.exists())
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "New harvests and supplies are on their way.")

    def test_public_site_uses_full_brand_name(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, "· InnovateFarmEasy360</title>")
        self.assertContains(response, "aria-label=\"InnovateFarmEasy360 home\"")
        self.assertContains(response, "InnovateFarmEasy360 ·")

    def test_public_page_has_canonical_and_private_page_is_noindex(self):
        with override_settings(SITE_URL="https://farm.example"):
            public_response = self.client.get(reverse("home"))
            private_response = self.client.get(reverse("login"))

        self.assertContains(public_response, '<meta name="robots" content="index,follow">')
        self.assertContains(
            public_response,
            '<link rel="canonical" href="https://farm.example/">',
        )
        self.assertContains(private_response, '<meta name="robots" content="noindex,nofollow">')
        self.assertNotContains(private_response, 'rel="canonical"')

    def test_robots_and_sitemap_list_only_public_pages(self):
        robots = self.client.get(reverse("robots_txt"))
        sitemap = self.client.get(reverse("sitemap_xml"))

        self.assertEqual(robots.status_code, 200)
        self.assertIn("Disallow: /dashboard/", robots.content.decode())
        self.assertIn("Sitemap: http://127.0.0.1:8000/sitemap.xml", robots.content.decode())
        self.assertEqual(sitemap.status_code, 200)
        self.assertIn(b"http://127.0.0.1:8000/marketplace/", sitemap.content)
        self.assertNotIn(b"/dashboard/", sitemap.content)

    def test_health_checks_database_and_is_not_cached(self):
        response = self.client.get(reverse("health"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "database": "ok"})
        self.assertEqual(response["Cache-Control"], "no-store")

        with patch("market.views.connection.cursor", side_effect=OperationalError):
            unavailable = self.client.get(reverse("health"))
        self.assertEqual(unavailable.status_code, 503)
        self.assertEqual(unavailable.json(), {"status": "unavailable"})

    def test_health_hides_pending_migrations_from_public(self):
        migration = SimpleNamespace(app_label="market", name="0001_private_migration")
        with patch("market.views.MigrationExecutor") as executor:
            executor.return_value.loader.graph.leaf_nodes.return_value = [("market", migration.name)]
            executor.return_value.migration_plan.return_value = [(migration, False)]
            response = self.client.get(reverse("health"))

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json(), {"status": "unavailable"})
        self.assertNotIn(migration.name, response.content.decode())

    def test_super_admin_health_reports_pending_migrations(self):
        migration = SimpleNamespace(app_label="market", name="0001_private_migration")
        super_admin = User.objects.create_superuser(
            email="health-admin@example.test",
            password="StrongPassword123!",
        )
        self.client.force_login(super_admin)

        with patch("market.views.MigrationExecutor") as executor:
            executor.return_value.loader.graph.leaf_nodes.return_value = [("market", migration.name)]
            executor.return_value.migration_plan.return_value = [(migration, False)]
            response = self.client.get(reverse("health"))

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["status"], "migration_required")
        self.assertEqual(
            response.json()["pending_migrations"],
            [{"app": "market", "name": migration.name}],
        )

    def test_custom_500_page_renders_without_authentication_middleware(self):
        from .views import server_error

        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        response = server_error(request)

        self.assertEqual(response.status_code, 500)
        self.assertContains(response, "We hit a temporary problem", status_code=500)

    def test_production_exceptions_log_tracebacks_but_return_generic_500_page(self):
        from django.urls import path

        urlconf = ModuleType("production_error_urlconf")

        def failing_view(request):
            raise RuntimeError("private production failure marker")

        urlconf.urlpatterns = [path("failure/", failing_view)]
        urlconf.handler500 = "market.views.server_error"
        client = Client(raise_request_exception=False)
        with override_settings(
            ROOT_URLCONF=urlconf,
            DEBUG=False,
            SECURE_SSL_REDIRECT=False,
        ):
            with self.assertLogs("django.request", level="ERROR") as captured:
                response = client.get("/failure/")

        self.assertEqual(response.status_code, 500)
        self.assertContains(response, "We hit a temporary problem", status_code=500)
        self.assertNotContains(response, "private production failure marker", status_code=500)
        self.assertIn("Traceback", captured.output[0])
        self.assertIn("private production failure marker", captured.output[0])

    @override_settings(DEBUG=False, CODESPACES=True)
    def test_request_exception_signal_prints_traceback_in_development(self):
        exception = RuntimeError("test traceback")
        with patch("market.signals.traceback.print_exception") as print_exception:
            try:
                raise exception
            except RuntimeError:
                got_request_exception.send(
                    sender=None,
                    request=RequestFactory().get("/"),
                )

        print_exception.assert_called_once_with(
            RuntimeError, exception, exception.__traceback__, file=sys.stderr
        )

    def test_public_pages_and_role_dashboards_render(self):
        public_urls = [
            "home",
            "about",
            "contact",
            "privacy",
            "terms",
            "refunds",
            "marketplace",
            "job_board",
            "vehicle_board",
            "bulk_board",
        ]
        for name in public_urls:
            with self.subTest(page=name):
                self.assertEqual(self.client.get(reverse(name)).status_code, 200)

    def test_local_static_pipeline_resolves_css_and_javascript_assets(self):
        response = self.client.get(reverse("home"))
        self.assertContains(response, f'<link rel="stylesheet" href="{static("market/site.css")}">')
        self.assertContains(response, f'<script src="{static("market/site.js")}" defer></script>')
        self.assertIsNotNone(finders.find("market/site.css"))
        self.assertIsNotNone(finders.find("market/site.js"))

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_missing_manifest_does_not_break_favicon_or_custom_404(self):
        response = self.client.get("/favicon.ico", secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response["Location"], static("market/favicon.svg"))

        response = self.client.get("/this-route-does-not-exist/", secure=True)
        self.assertEqual(response.status_code, 404)
        self.assertContains(response, "We couldn't find that page", status_code=404)

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_super_admin_registration_uses_custom_forbidden_page(self):
        response = self.client.get(
            reverse("register", kwargs={"role": User.Role.ADMIN}),
            secure=True,
        )
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "Access denied", status_code=403)
        self.assertContains(
            response,
            "You do not have permission to access this page.",
            status_code=403,
        )

    @override_settings(DEBUG=False, SECURE_SSL_REDIRECT=False)
    def test_static_assets_are_served_with_debug_disabled_locally(self):
        css = self.client.get(static("market/site.css"), secure=True)
        js = self.client.get(static("market/site.js"), secure=True)
        css_content = b"".join(css.streaming_content).decode()
        self.assertEqual(css.status_code, 200)
        self.assertEqual(css["Content-Type"], "text/css")
        self.assertIn("--color-primary: #1B5E3A", css_content)
        self.assertIn('"Noto Sans", "Noto Sans Gujarati", "Noto Sans Devanagari", sans-serif', css_content)
        self.assertIn('input[type="checkbox"], input[type="radio"]', css_content)
        self.assertIn("overflow-x: auto", css_content)
        self.assertIn("@media (max-width: 380px)", css_content)
        self.assertEqual(js.status_code, 200)
        self.assertIn("javascript", js["Content-Type"])
        self.assertContains(js, "handleRazorpayCheckout")

        for role, _label in User.Role.choices:
            if role == User.Role.ADMIN:
                user = User.objects.create_superuser(
                    email="admin-render@example.test", password="StrongPassword123!"
                )
            elif role == User.Role.AREA_ADMIN:
                user = User(
                    email=f"{role}@render.example.test",
                    role=role,
                    is_active=True,
                )
                user.set_password("StrongPassword123!")
                user.save()
                area = ServiceArea.objects.create(district="Render District")
                AreaAdminAssignment.objects.create(administrator=user, area=area)
            else:
                user = User.objects.create_user(
                    email=f"{role}@render.example.test",
                    password="StrongPassword123!",
                    role=role,
                    is_active=True,
                )
            if role == User.Role.DRIVER:
                DriverProfile.objects.create(
                    user=user,
                    licence_number="DL-RENDER",
                    licence_type="LMV",
                    licence_expiry=timezone.localdate() + timedelta(days=365),
                    licence_document_id="private/render-driver.pdf",
                    licence_document_format="pdf",
                    experience_years=1,
                    service_districts="Ahmedabad",
                )
            elif role == User.Role.LAB_OWNER:
                LabProfile.objects.create(
                    user=user,
                    lab_name="Render Lab",
                    registration_number="LAB-RENDER",
                    address="Ahmedabad",
                    service_areas="Ahmedabad",
                    registration_document_id="private/render-lab.pdf",
                    registration_document_format="pdf",
                )
            with self.subTest(role=role):
                if role in {User.Role.ADMIN, User.Role.AREA_ADMIN}:
                    force_login_admin(self.client, user)
                else:
                    self.client.force_login(user)
                if role == User.Role.AREA_ADMIN:
                    response = self.client.get(reverse("area_admin_dashboard"))
                elif role == User.Role.ADMIN:
                    response = self.client.get(reverse("role_dashboard", kwargs={"role": role}))
                    self.assertRedirects(response, reverse("super_admin_dashboard"))
                    continue
                else:
                    response = self.client.get(reverse("role_dashboard", kwargs={"role": role}))
                self.assertEqual(response.status_code, 200)


class RoleLanguageRouteSmokeTests(TestCase):
    public_pages = (
        "home",
        "about",
        "privacy",
        "terms",
        "refunds",
        "contact",
        "marketplace",
        "tractor_board",
        "equipment_board",
        "job_board",
        "vehicle_board",
        "driver_board",
        "lab_board",
        "bulk_board",
    )
    role_pages = {
        User.Role.FARMER: ("listing_create", "my_listings", "job_create"),
        User.Role.SHOPKEEPER: ("listing_create", "my_listings"),
        User.Role.PHARMA: ("listing_create", "my_listings"),
        User.Role.COMPANY: ("listing_create", "my_listings", "bulk_create"),
        User.Role.WORKER: ("job_board",),
        User.Role.VEHICLE: ("vehicle_create", "driver_board"),
        User.Role.DRIVER: ("driver_board",),
        User.Role.LAB_OWNER: ("lab_test_create", "lab_board"),
        User.Role.TRACTOR_DEALER: ("tractor_listing_create", "tractor_board"),
        User.Role.EQUIPMENT_DEALER: ("equipment_listing_create", "equipment_board"),
    }
    form_pages = {
        User.Role.FARMER: ("listing_create", "job_create"),
        User.Role.SHOPKEEPER: ("listing_create",),
        User.Role.PHARMA: ("listing_create",),
        User.Role.COMPANY: ("listing_create", "bulk_create"),
        User.Role.VEHICLE: ("vehicle_create",),
        User.Role.LAB_OWNER: ("lab_test_create",),
        User.Role.TRACTOR_DEALER: ("tractor_listing_create",),
        User.Role.EQUIPMENT_DEALER: ("equipment_listing_create",),
    }

    def setUp(self):
        self.users = {}
        for role, _label in User.Role.choices:
            email = f"route-smoke-{role}@example.test"
            if role == User.Role.ADMIN:
                user = User.objects.create_superuser(
                    email=email,
                    password="StrongPassword123!",
                )
            elif role == User.Role.AREA_ADMIN:
                user = User(
                    email=email,
                    role=role,
                    district="Ahmedabad",
                    pincode="380001",
                    is_active=True,
                    email_verified=True,
                    account_status=User.AccountStatus.APPROVED,
                )
                user.set_password("StrongPassword123!")
                user.save()
            else:
                user = User.objects.create_user(
                    email=email,
                    password="StrongPassword123!",
                    role=role,
                    district="Ahmedabad",
                    pincode="380001",
                    is_active=True,
                    email_verified=True,
                    account_status=User.AccountStatus.APPROVED,
                )
            self.users[role] = user

        area = ServiceArea.objects.create(district="Ahmedabad", pincode="380001")
        AreaAdminAssignment.objects.create(
            administrator=self.users[User.Role.AREA_ADMIN],
            area=area,
            permissions=["users", "documents", "listings", "professionals", "complaints", "orders"],
        )

    def client_for(self, role, language):
        client = Client(raise_request_exception=False)
        if role == "visitor":
            pass
        elif role in {User.Role.ADMIN, User.Role.AREA_ADMIN}:
            force_login_admin(client, self.users[role])
        else:
            client.force_login(self.users[role])
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        return client

    def assert_no_server_error(self, client, route_name, kwargs=None):
        response = client.get(reverse(route_name, kwargs=kwargs), follow=True)
        self.assertLess(
            response.status_code,
            500,
            f"{route_name} returned HTTP {response.status_code}",
        )

    def test_role_pages_and_public_routes_render_in_every_language_without_market_data(self):
        account_pages = (
            "account_profile",
            "account_documents",
            "account_payments",
            "account_security",
            "account_payout",
            "notifications",
            "complaint_create",
        )
        for language, _language_name in settings.LANGUAGES:
            for role in ("visitor", *self.users.keys()):
                with self.subTest(language=language, role=role):
                    client = self.client_for(role, language)
                    for route_name in self.public_pages:
                        self.assert_no_server_error(client, route_name)
                    if role == "visitor":
                        for route_name in (
                            "login",
                            "register_roles",
                            "forgot_password",
                            "area_admin_apply",
                        ):
                            self.assert_no_server_error(client, route_name)
                        self.assertIn(
                            client.get(reverse("dashboard")).status_code,
                            {302, 403},
                        )
                        continue

                    for route_name in account_pages:
                        self.assert_no_server_error(client, route_name)
                    self.assert_no_server_error(client, "dashboard")

                    if role == User.Role.ADMIN:
                        self.assert_no_server_error(client, "super_admin_dashboard")
                        self.assertIn(
                            client.get(reverse("area_admin_dashboard")).status_code,
                            {302, 403},
                        )
                    elif role == User.Role.AREA_ADMIN:
                        self.assert_no_server_error(client, "area_admin_dashboard")
                        self.assertIn(
                            client.get(reverse("super_admin_dashboard")).status_code,
                            {302, 403},
                        )
                    else:
                        self.assert_no_server_error(
                            client,
                            "role_dashboard",
                            {"role": role},
                        )

                    for route_name in self.role_pages.get(role, ()):
                        self.assert_no_server_error(client, route_name)
                    for route_name in self.form_pages.get(role, ()):
                        self.assert_no_server_error(client, route_name)
                        response = client.post(reverse(route_name), {})
                        self.assertLess(response.status_code, 500)

    def test_populated_marketplace_renders_for_every_role_and_language(self):
        smoke_seller = User.objects.create_user(
            email="route-smoke-listing-seller@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            district="Ahmedabad",
            pincode="380001",
            is_active=True,
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
        )
        VerificationDocument.objects.create(
            user=smoke_seller,
            kind=VerificationDocument.Kind.LAND_RECORD,
            public_id="route-smoke/other-seller-land-record.pdf",
            resource_type="raw",
            file_format="pdf",
            status=VerificationDocument.Status.VERIFIED,
        )
        Listing.objects.create(
            seller=smoke_seller,
            title="Smoke-test approved wheat",
            description="A listing used by route smoke tests.",
            category=Listing.Category.CROPS,
            price="25.00",
            quantity="5.000",
            unit="kg",
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        for language, _language_name in settings.LANGUAGES:
            for role in ("visitor", *self.users.keys()):
                with self.subTest(language=language, role=role):
                    client = self.client_for(role, language)
                    response = client.get(reverse("marketplace"))
                    self.assertLess(response.status_code, 500)
                    self.assertContains(response, "Smoke-test approved wheat")


class VerificationDocumentTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(
            email="documents@example.test",
            password="StrongPassword123!",
            role=User.Role.PHARMA,
            is_active=True,
        )

    @override_settings(
        CLOUDINARY_URL="cloudinary://key:secret@farm",
    )
    @patch(
        "market.services.cloudinary.config",
        return_value=SimpleNamespace(api_key="key", api_secret="secret", cloud_name="farm"),
    )
    def test_document_upload_signature_is_user_scoped_and_authenticated(self, _cloudinary_config):
        signed = create_document_upload_signature(self.owner)
        params = {
            key: value
            for key, value in signed.items()
            if key not in {"api_key", "cloud_name", "signature"}
        }
        self.assertEqual(params["folder"], f"innovatefarm/verification/{self.owner.pk}")
        self.assertEqual(params["asset_folder"], params["folder"])
        self.assertEqual(params["public_id_prefix"], params["folder"])
        self.assertEqual(params["type"], "authenticated")
        self.assertNotIn("upload_preset", params)
        self.assertEqual(
            signed["signature"],
            cloudinary.utils.api_sign_request(params, "secret"),
        )

    @override_settings(CLOUDINARY_URL="cloudinary://key:secret@farm")
    @patch(
        "market.services.cloudinary.config",
        return_value=SimpleNamespace(api_key="key", api_secret="secret", cloud_name="farm"),
    )
    def test_listing_image_signature_supports_dynamic_and_legacy_folders(self, _cloudinary_config):
        signed = create_upload_signature(self.owner)
        params = {
            key: value
            for key, value in signed.items()
            if key not in {"api_key", "cloud_name", "signature"}
        }
        folder = f"innovatefarm/{self.owner.pk}/dealer-media"
        self.assertEqual(params["folder"], folder)
        self.assertEqual(params["asset_folder"], folder)
        self.assertEqual(params["public_id_prefix"], folder)
        self.assertNotIn("upload_preset", params)
        self.assertEqual(
            signed["signature"],
            cloudinary.utils.api_sign_request(params, "secret"),
        )

    @patch(
        "market.services.cloudinary.api.resource",
        return_value={
            "public_id": "innovatefarm/verification/1/licence",
            "type": "authenticated",
            "bytes": 1024,
            "format": "pdf",
        },
    )
    def test_private_asset_must_be_account_scoped_and_within_size_limit(self, cloudinary_resource):
        document = validate_verification_asset(
            self.owner,
            VerificationDocument.Kind.PHARMACY_LICENCE,
            f"innovatefarm/verification/{self.owner.pk}/licence",
            "raw",
            "pdf",
        )
        self.assertEqual(document.user, self.owner)

    @patch(
        "market.services.cloudinary.api.resource",
        return_value={
            "public_id": "innovatefarm/verification/1/licence",
            "type": "authenticated",
            "bytes": 1024,
            "format": "pdf",
        },
    )
    def test_document_asset_rejects_files_over_ten_megabytes(self, cloudinary_resource):
        document = validate_verification_asset(
            self.owner,
            VerificationDocument.Kind.PHARMACY_LICENCE,
            f"innovatefarm/verification/{self.owner.pk}/licence",
            "raw",
            "pdf",
        )
        self.assertEqual(document.status, VerificationDocument.Status.PENDING)
        cloudinary_resource.return_value["bytes"] = 10 * 1024 * 1024 + 1
        with self.assertRaises(ValidationError):
            validate_verification_asset(
                self.owner,
                VerificationDocument.Kind.PHARMACY_LICENCE,
                f"innovatefarm/verification/{self.owner.pk}/large",
                "raw",
                "pdf",
            )

    @override_settings(CLOUDINARY_URL="cloudinary://key:secret@farm")
    @patch("cloudinary.utils.private_download_url", return_value="https://media.example/signed-document")
    @patch("cloudinary.config", return_value=SimpleNamespace(api_key="key", api_secret="secret", cloud_name="farm"))
    def test_private_download_is_only_available_to_owner_or_staff(self, _config, private_url):
        document = VerificationDocument.objects.create(
            user=self.owner,
            kind=VerificationDocument.Kind.PHARMACY_LICENCE,
            public_id=f"innovatefarm/verification/{self.owner.pk}/licence",
            resource_type="raw",
            file_format="pdf",
        )
        other = User.objects.create_user(
            email="other@example.test", password="StrongPassword123!", role=User.Role.FARMER
        )
        self.client.force_login(other)
        response = self.client.get(
            reverse("verification_document_download", kwargs={"document_id": document.pk})
        )
        self.assertEqual(response.status_code, 403)
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("verification_document_download", kwargs={"document_id": document.pk})
        )
        self.assertRedirects(response, "https://media.example/signed-document", fetch_redirect_response=False)
        private_url.assert_called_once()

    @override_settings(CLOUDINARY_URL="")
    def test_private_download_reports_missing_cloudinary_configuration(self):
        document = VerificationDocument.objects.create(
            user=self.owner,
            kind=VerificationDocument.Kind.PHARMACY_LICENCE,
            public_id=f"innovatefarm/verification/{self.owner.pk}/licence",
            resource_type="raw",
            file_format="pdf",
        )
        self.client.force_login(self.owner)
        response = self.client.get(
            reverse("verification_document_download", kwargs={"document_id": document.pk})
        )
        self.assertEqual(response.status_code, 503)
        self.assertContains(response, "temporarily unavailable", status_code=503)


class AddedRoleSecurityTests(TestCase):
    def setUp(self):
        self.farmer = User.objects.create_user(
            email="new-role-farmer@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            is_active=True,
            email_verified=True,
            phone="+919876500001",
            district="Ahmedabad",
            pincode="380001",
        )
        self.super_admin = User.objects.create_superuser(
            email="super-admin@example.test",
            password="StrongPassword123!",
        )

    def test_role_groups_grant_only_matching_dashboard_permissions(self):
        self.assertTrue(self.farmer.has_perm("market.access_farmer"))
        self.assertFalse(self.farmer.has_perm("market.access_company"))
        self.client.force_login(self.farmer)
        self.assertEqual(
            self.client.get(reverse("role_dashboard", kwargs={"role": "farmer"})).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(reverse("role_dashboard", kwargs={"role": "company"})).status_code,
            403,
        )

    def test_every_public_role_has_only_its_own_role_permission(self):
        public_roles = [
            User.Role.FARMER,
            User.Role.SHOPKEEPER,
            User.Role.PHARMA,
            User.Role.COMPANY,
            User.Role.WORKER,
            User.Role.DELIVERY,
            User.Role.VEHICLE,
            User.Role.DRIVER,
            User.Role.LAB_OWNER,
            User.Role.TRACTOR_DEALER,
            User.Role.EQUIPMENT_DEALER,
        ]
        for role in public_roles:
            user = User.objects.create_user(
                email=f"role-{role}@example.test",
                password="StrongPassword123!",
                role=role,
            )
            for candidate in public_roles:
                with self.subTest(role=role, candidate=candidate):
                    self.assertEqual(
                        user.has_perm(f"market.access_{candidate}"),
                        role == candidate,
                    )

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_email_verified_user_cannot_log_in_before_account_approval(self):
        response = self.client.post(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            registration_data(email="pending-access@example.test"),
        )
        self.assertRedirects(response, reverse("verify_otp"))
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        self.client.post(reverse("verify_otp"), {"code": code})
        user = User.objects.get(email="pending-access@example.test")
        self.assertEqual(user.account_status, User.AccountStatus.PENDING)
        self.assertEqual(self.client.get(reverse("account_status")).status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        self.assertEqual(self.client.get(reverse("account_profile")).status_code, 302)
        self.assertEqual(self.client.get(reverse("marketplace")).status_code, 200)
        dashboard = self.client.get(reverse("role_dashboard", kwargs={"role": "farmer"}))
        self.assertEqual(dashboard.status_code, 302)
        self.assertEqual(dashboard.url, f"{reverse('login')}?next=/dashboard/farmer/")

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_administrator_login_requires_email_otp(self):
        area_admin = User.objects.create(
            email="two-step-area@example.test",
            role=User.Role.AREA_ADMIN,
            is_active=True,
            email_verified=True,
        )
        area_admin.set_password("StrongPassword123!")
        area_admin.save()
        response = self.client.post(
            reverse("login"),
            {"email": area_admin.email, "password": "StrongPassword123!"},
        )
        self.assertRedirects(response, reverse("verify_otp"))
        self.assertNotIn("_auth_user_id", self.client.session)
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        challenge = OTPChallenge.objects.get(email=area_admin.email)
        self.assertEqual(challenge.purpose, OTPChallenge.Purpose.ADMIN_LOGIN)
        response = self.client.post(reverse("verify_otp"), {"code": code})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("dashboard"))
        self.assertIn("_auth_user_id", self.client.session)

    def test_payout_details_are_encrypted_and_only_available_after_approval(self):
        self.client.force_login(self.farmer)
        response = self.client.post(
            reverse("payout_details_save"),
            {
                "bank_account_name": "Asha Patel",
                "bank_account_number": "123456789012",
                "ifsc_code": "ABCD0123456",
                "upi_id": "asha@example",
                "current_password": "StrongPassword123!",
            },
        )
        self.assertRedirects(response, reverse("account_payout"))
        payout = PayoutDetails.objects.get(user=self.farmer)
        self.assertNotIn("123456789012", payout.bank_details_encrypted)
        self.assertNotIn("asha@example", payout.upi_id_encrypted)
        self.assertEqual(payout.bank_account_mask, "****9012")
        self.assertEqual(payout.upi_id_mask, "a***@example")

        pending = User.objects.create_user(
            email="pending-payout@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            account_status=User.AccountStatus.PENDING,
            is_active=True,
        )
        self.client.force_login(pending)
        response = self.client.post(
            reverse("payout_details_save"),
            {"upi_id": "pending@example"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("account_status"))
        self.assertFalse(PayoutDetails.objects.filter(user=pending).exists())

    def test_lab_owner_cannot_exceed_ten_active_requests(self):
        lab_user = User.objects.create_user(
            email="capacity-lab@example.test",
            password="StrongPassword123!",
            role=User.Role.LAB_OWNER,
            is_active=True,
        )
        lab = LabProfile.objects.create(
            user=lab_user,
            lab_name="Capacity Lab",
            registration_number="LAB-CAP",
            address="Ahmedabad",
            service_areas="Ahmedabad",
            registration_document_id="private/capacity.pdf",
            registration_document_format="pdf",
            approved=True,
        )
        VerificationDocument.objects.create(
            user=lab_user,
            kind=VerificationDocument.Kind.ACCREDITATION,
            public_id="private/capacity-lab/accreditation.pdf",
            resource_type="raw",
            file_format="pdf",
            status=VerificationDocument.Status.VERIFIED,
        )
        test = LabTest.objects.create(
            lab=lab,
            name="Soil nutrients",
            category=LabTest.Category.SOIL,
            description="Soil report",
            price=Decimal("200"),
            status=Listing.Status.APPROVED,
            active=True,
        )
        for index in range(10):
            LabBooking.objects.create(
                farmer=self.farmer,
                lab=lab,
                test=test,
                sample_description=f"Sample {index}",
                amount=test.price,
                payment_method=LabBooking.PaymentMethod.COD,
            )
        self.client.force_login(self.farmer)
        response = self.client.post(
            reverse("lab_booking_create", kwargs={"test_id": test.pk}),
            {"sample_description": "Eleventh sample", "payment_method": LabBooking.PaymentMethod.COD},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "limit of 10 active requests")
        self.assertEqual(LabBooking.objects.filter(lab=lab).count(), 10)

    def test_area_admin_permission_selection_is_enforced_server_side(self):
        area_admin = User.objects.create(
            email="limited-area-admin@example.test",
            role=User.Role.AREA_ADMIN,
            is_active=True,
        )
        area_admin.set_password("StrongPassword123!")
        area_admin.save()
        area = ServiceArea.objects.create(district="Ahmedabad")
        assignment = AreaAdminAssignment.objects.create(
            administrator=area_admin,
            area=area,
            permissions=["complaints"],
        )
        target = User.objects.create_user(
            email="permission-target@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            district="Ahmedabad",
            is_active=True,
        )
        force_login_admin(self.client, area_admin)
        response = self.client.post(
            reverse("area_admin_user_action", kwargs={"user_id": target.pk}),
            {"action": "suspend", "reason": "Not permitted"},
        )
        self.assertEqual(response.status_code, 403)
        target.refresh_from_db()
        self.assertEqual(target.account_status, User.AccountStatus.APPROVED)
        self.assertEqual(assignment.permissions, ["complaints"])

    def test_area_admin_dashboard_filters_listings_by_owner_area(self):
        area_admin = User.objects.create(
            email="area-dashboard@example.test",
            role=User.Role.AREA_ADMIN,
            is_active=True,
            email_verified=True,
        )
        area_admin.set_password("StrongPassword123!")
        area_admin.save()
        area = ServiceArea.objects.create(district="Ahmedabad", pincode="380001")
        AreaAdminAssignment.objects.create(
            administrator=area_admin,
            area=area,
            permissions=["listings"],
        )
        force_login_admin(self.client, area_admin)

        response = self.client.get(reverse("area_admin_dashboard"))

        self.assertEqual(response.status_code, 200)

    def test_public_registration_rejects_both_administrator_roles(self):
        for role in (User.Role.ADMIN, User.Role.AREA_ADMIN):
            with self.subTest(role=role):
                response = self.client.get(reverse("register", kwargs={"role": role}))
                self.assertEqual(response.status_code, 403)
        with self.assertRaisesMessage(ValueError, "Administrative accounts"):
            User.objects.create_user(
                email="uninvited-area-admin@example.test",
                password="StrongPassword123!",
                role=User.Role.AREA_ADMIN,
            )

    @override_settings(DEBUG=True)
    def test_demo_command_creates_public_roles_without_privileged_accounts(self):
        output = StringIO()
        administrator_count = User.objects.filter(
            role__in=[User.Role.ADMIN, User.Role.AREA_ADMIN]
        ).count()
        call_command("load_demo_data", stdout=output)
        public_roles = {
            User.Role.FARMER,
            User.Role.SHOPKEEPER,
            User.Role.PHARMA,
            User.Role.COMPANY,
            User.Role.WORKER,
            User.Role.DELIVERY,
            User.Role.VEHICLE,
            User.Role.DRIVER,
            User.Role.LAB_OWNER,
        }
        created_roles = set(
            User.objects.exclude(role__in=[User.Role.ADMIN, User.Role.AREA_ADMIN])
            .values_list("role", flat=True)
        )
        self.assertTrue(public_roles.issubset(created_roles))
        self.assertEqual(
            User.objects.filter(role__in=[User.Role.ADMIN, User.Role.AREA_ADMIN]).count(),
            administrator_count,
        )
        self.assertFalse(User.objects.filter(email="admin@example.test").exists())
        self.assertIn("driver, lab", output.getvalue())

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    @patch("market.views.issue_otp")
    @patch(
        "market.views.validate_private_upload",
        return_value={"public_id": "verified/private/upload.pdf", "format": "pdf"},
    )
    @patch("market.views.verify_otp", return_value=True)
    def test_driver_and_laboratory_registration_reach_verified_dashboards(
        self, _verify_otp, validate_upload, issue_code
    ):
        registrations = {
            User.Role.DRIVER: {
                "licence_number": "DL-100",
                "licence_type": "LMV",
                "licence_expiry": (timezone.localdate() + timedelta(days=365)).isoformat(),
                "experience_years": "4",
                "service_districts": "Ahmedabad",
                "licence_photo_id": "registrations/nonce/licence",
                "licence_photo_format": "pdf",
            },
            User.Role.LAB_OWNER: {
                "lab_name": "Verified Soil Lab",
                "registration_number": "LAB-100",
                "lab_address": "Ahmedabad, Gujarat",
                "service_areas": "Ahmedabad",
                "lab_document_id": "registrations/nonce/accreditation",
                "lab_document_format": "pdf",
            },
        }
        for role, role_fields in registrations.items():
            with self.subTest(role=role):
                if self.client.session.get("_auth_user_id"):
                    self.client.logout()
                email = f"{role}@registration.example.test"
                response = self.client.post(
                    reverse("register", kwargs={"role": role}),
                    registration_data(
                        role,
                        first_name="New",
                        last_name="Member",
                        email=email,
                        **role_fields,
                    ),
                )
                self.assertRedirects(response, reverse("verify_otp"))
                user = User.objects.get(email=email)
                self.assertFalse(user.is_active)
                self.assertFalse(user.email_verified)
                if role == User.Role.DRIVER:
                    self.assertTrue(DriverProfile.objects.filter(user=user, approved=False).exists())
                else:
                    self.assertTrue(LabProfile.objects.filter(user=user, approved=False).exists())
                self.assertEqual(self.client.session["pending_verify_email"], email)
                response = self.client.post(reverse("verify_otp"), {"code": "123456"}, follow=True)
                self.assertEqual(response.status_code, 200)
                user.refresh_from_db()
                self.assertFalse(user.is_active)
                self.assertEqual(user.account_status, User.AccountStatus.PENDING)
                self.assertTrue(user.email_verified)
                self.assertContains(response, "Driver" if role == User.Role.DRIVER else "Laboratory")
        self.assertEqual(validate_upload.call_count, 2)
        self.assertEqual(issue_code.call_count, 2)

    def test_driver_expiry_and_overlapping_trip_acceptance_are_rejected(self):
        driver = User.objects.create_user(
            email="driver-security@example.test",
            password="StrongPassword123!",
            role=User.Role.DRIVER,
            is_active=True,
        )
        profile = DriverProfile.objects.create(
            user=driver,
            licence_number="DL-1",
            licence_type="LMV",
            licence_expiry=timezone.localdate() - timedelta(days=1),
            licence_document_id="private/driver.pdf",
            licence_document_format="pdf",
            experience_years=3,
            service_districts="Ahmedabad",
            approved=True,
        )
        requested = DriverTrip.objects.create(
            driver=profile,
            requester=self.farmer,
            pickup_at=timezone.now() + timedelta(days=1),
            duration_hours=2,
            pickup_district="Ahmedabad",
            destination="Anand",
            agreed_earnings=Decimal("900"),
        )
        with self.assertRaisesMessage(ValidationError, "licence has expired"):
            transition_driver_trip(requested, "accept", driver)

        profile.licence_expiry = timezone.localdate() + timedelta(days=30)
        profile.save(update_fields=["licence_expiry"])
        existing = DriverTrip.objects.create(
            driver=profile,
            requester=self.farmer,
            pickup_at=requested.pickup_at + timedelta(hours=1),
            duration_hours=2,
            pickup_district="Ahmedabad",
            destination="Vadodara",
            agreed_earnings=Decimal("1200"),
            status=DriverTrip.Status.ACCEPTED,
        )
        self.assertEqual(existing.status, DriverTrip.Status.ACCEPTED)
        with self.assertRaisesMessage(ValidationError, "overlaps another accepted trip"):
            transition_driver_trip(requested, "accept", driver)
        requested.refresh_from_db()
        self.assertEqual(requested.status, DriverTrip.Status.REQUESTED)

    def test_driver_trip_phone_is_visible_only_after_acceptance(self):
        driver = User.objects.create_user(
            email="driver-phone@example.test",
            password="StrongPassword123!",
            role=User.Role.DRIVER,
            is_active=True,
        )
        profile = DriverProfile.objects.create(
            user=driver,
            licence_number="DL-PHONE",
            licence_type="LMV",
            licence_expiry=timezone.localdate() + timedelta(days=365),
            licence_document_id="private/driver-phone.pdf",
            licence_document_format="pdf",
            service_districts="Ahmedabad",
            approved=True,
        )
        trip = DriverTrip.objects.create(
            driver=profile,
            requester=self.farmer,
            pickup_at=timezone.now() + timedelta(days=1),
            duration_hours=1,
            pickup_district="Ahmedabad",
            destination="Anand",
            agreed_earnings=Decimal("700"),
        )
        self.client.force_login(driver)
        url = reverse("role_dashboard", kwargs={"role": User.Role.DRIVER})
        self.assertEqual(
            self.client.get(reverse("role_dashboard", kwargs={"role": User.Role.LAB_OWNER})).status_code,
            403,
        )
        self.assertNotContains(self.client.get(url), self.farmer.phone)
        trip = transition_driver_trip(trip, "accept", driver)
        self.assertContains(self.client.get(url), self.farmer.phone)
        trip = transition_driver_trip(trip, "start", driver)
        trip = transition_driver_trip(trip, "complete", driver)
        self.assertEqual(trip.status, DriverTrip.Status.COMPLETED)
        self.assertContains(self.client.get(url), "₹700")

    @patch("market.views._private_cloudinary_download", return_value=HttpResponse("private"))
    def test_area_admin_cannot_reach_another_area_by_direct_object_id(self, private_download):
        area_admin = User(
            email="area-admin@example.test",
            role=User.Role.AREA_ADMIN,
            is_active=True,
            is_staff=False,
            is_superuser=False,
        )
        area_admin.set_password("StrongPassword123!")
        area_admin.save()
        assigned_area = ServiceArea.objects.create(district="Ahmedabad")
        AreaAdminAssignment.objects.create(
            administrator=area_admin,
            area=assigned_area,
            permissions=["users", "documents"],
        )
        outside_user = User.objects.create_user(
            email="outside-area@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            is_active=True,
            district="Surat",
            pincode="395003",
        )
        inside_user = User.objects.create_user(
            email="inside-area@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            is_active=True,
            district="Ahmedabad",
            pincode="380002",
        )
        outside_document = VerificationDocument.objects.create(
            user=outside_user,
            kind=VerificationDocument.Kind.PHARMACY_LICENCE,
            public_id="private/outside/licence",
            resource_type="raw",
            file_format="pdf",
        )
        inside_document = VerificationDocument.objects.create(
            user=inside_user,
            kind=VerificationDocument.Kind.PHARMACY_LICENCE,
            public_id="private/inside/licence",
            resource_type="raw",
            file_format="pdf",
        )
        force_login_admin(self.client, area_admin)
        response = self.client.post(
            reverse("area_admin_user_action", kwargs={"user_id": outside_user.pk}),
            {"action": "suspend"},
        )
        self.assertEqual(response.status_code, 404)
        outside_download = self.client.get(
            reverse("verification_document_download", kwargs={"document_id": outside_document.pk})
        )
        self.assertEqual(outside_download.status_code, 403)
        inside_download = self.client.get(
            reverse("verification_document_download", kwargs={"document_id": inside_document.pk})
        )
        self.assertEqual(inside_download.status_code, 200)
        private_download.assert_called_once_with("private/inside/licence", "pdf", "raw")
        outside_user.refresh_from_db()
        self.assertTrue(outside_user.is_active)
        self.assertEqual(self.client.get("/admin/").status_code, 302)

    def test_area_admin_complaint_form_posts_with_csrf_protection(self):
        area_admin = User(
            email="area-complaints@example.test",
            role=User.Role.AREA_ADMIN,
            is_active=True,
        )
        area_admin.set_password("StrongPassword123!")
        area_admin.save()
        area = ServiceArea.objects.create(district="Ahmedabad")
        AreaAdminAssignment.objects.create(
            administrator=area_admin,
            area=area,
            permissions=["complaints"],
        )
        complaint = Complaint.objects.create(
            submitted_by=self.farmer,
            subject="Delayed order",
            description="Please help resolve this order issue.",
            district="Ahmedabad",
            pincode="380001",
        )
        client = Client(enforce_csrf_checks=True)
        force_login_admin(client, area_admin)
        response = client.get(reverse("area_admin_dashboard"))
        csrf_token = re.search(
            rb'name="csrfmiddlewaretoken" value="([^"]+)"',
            response.content,
        ).group(1).decode()
        response = client.post(
            reverse("area_admin_complaint_action", kwargs={"complaint_id": complaint.pk}),
            {
                "csrfmiddlewaretoken": csrf_token,
                "status": Complaint.Status.INVESTIGATING,
                "resolution_note": "We are reviewing the issue.",
            },
        )
        self.assertEqual(response.status_code, 302)
        complaint.refresh_from_db()
        self.assertEqual(complaint.status, Complaint.Status.INVESTIGATING)
        self.assertEqual(complaint.resolution_note, "We are reviewing the issue.")

    @patch("market.views._private_cloudinary_download", return_value=HttpResponse("private"))
    def test_lab_report_is_limited_to_farmer_lab_and_super_admin(self, private_download):
        lab_user = User.objects.create_user(
            email="lab-report-owner@example.test",
            password="StrongPassword123!",
            role=User.Role.LAB_OWNER,
            is_active=True,
        )
        other_farmer = User.objects.create_user(
            email="other-lab-farmer@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            is_active=True,
        )
        lab = LabProfile.objects.create(
            user=lab_user,
            lab_name="Private Test Lab",
            registration_number="LAB-123",
            address="Ahmedabad",
            service_areas="Ahmedabad",
            registration_document_id="private/lab.pdf",
            registration_document_format="pdf",
            approved=True,
        )
        test = LabTest.objects.create(
            lab=lab,
            name="Soil nutrients",
            category=LabTest.Category.SOIL,
            description="Soil report",
            price=Decimal("500"),
        )
        booking = LabBooking.objects.create(
            farmer=self.farmer,
            lab=lab,
            test=test,
            sample_description="Soil sample",
            amount=Decimal("500"),
            payment_method=LabBooking.PaymentMethod.COD,
        )
        report = LabReport.objects.create(
            booking=booking,
            public_id="private/lab-reports/report",
            file_format="pdf",
        )
        url = reverse("lab_report_download", kwargs={"report_id": report.pk})
        self.client.force_login(other_farmer)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.farmer)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.force_login(lab_user)
        self.assertEqual(self.client.get(url).status_code, 200)
        area_admin = User(
            email="lab-report-area-admin@example.test",
            role=User.Role.AREA_ADMIN,
            is_active=True,
        )
        area_admin.set_password("StrongPassword123!")
        area_admin.save()
        force_login_admin(self.client, area_admin)
        self.assertEqual(self.client.get(url).status_code, 403)
        force_login_admin(self.client, self.super_admin)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertEqual(private_download.call_count, 3)

    @override_settings(
        RAZORPAY_KEY_ID="rzp_test_id",
        RAZORPAY_KEY_SECRET="razorpay-test-secret",
        RAZORPAY_WEBHOOK_SECRET="webhook-test-secret",
    )
    @patch("market.services.razorpay.Client")
    def test_lab_payment_uses_database_amount_and_signed_idempotent_webhook(self, client_class):
        lab_user = User.objects.create_user(
            email="lab-payment-owner@example.test",
            password="StrongPassword123!",
            role=User.Role.LAB_OWNER,
            is_active=True,
        )
        lab = LabProfile.objects.create(
            user=lab_user,
            lab_name="Payment Test Lab",
            registration_number="LAB-PAY",
            address="Ahmedabad",
            service_areas="Ahmedabad",
            registration_document_id="private/lab-payment.pdf",
            registration_document_format="pdf",
            approved=True,
        )
        test = LabTest.objects.create(
            lab=lab,
            name="Water analysis",
            category=LabTest.Category.WATER,
            description="Water report",
            price=Decimal("650"),
        )
        booking = LabBooking.objects.create(
            farmer=self.farmer,
            lab=lab,
            test=test,
            sample_description="Water sample",
            amount=test.price,
            payment_method=LabBooking.PaymentMethod.RAZORPAY,
        )
        client_class.return_value.order.create.return_value = {"id": "lab_order_650"}
        payment = create_lab_razorpay_order(booking)
        client_class.return_value.order.create.assert_called_once_with(
            {
                "amount": 65000,
                "currency": "INR",
                "receipt": f"lab-{booking.pk}",
                "notes": {"lab_booking_id": str(booking.pk)},
            }
        )
        verify_lab_razorpay_payment(
            payment,
            "lab_order_650",
            "lab_payment_650",
            "valid-checkout-signature",
        )
        client_class.return_value.utility.verify_payment_signature.assert_called_once_with(
            {
                "razorpay_order_id": "lab_order_650",
                "razorpay_payment_id": "lab_payment_650",
                "razorpay_signature": "valid-checkout-signature",
            }
        )
        body = json.dumps(
            {
                "event": "payment.captured",
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "lab_payment_650",
                            "order_id": "lab_order_650",
                            "amount": 65000,
                        }
                    }
                },
            }
        ).encode()
        signature = hmac.new(
            b"webhook-test-secret",
            body,
            hashlib.sha256,
        ).hexdigest()
        url = reverse("razorpay_webhook")
        headers = {
            "HTTP_X_RAZORPAY_SIGNATURE": signature,
            "HTTP_X_RAZORPAY_EVENT_ID": "lab-event-650",
        }
        self.assertEqual(
            self.client.post(url, body, content_type="application/json", **headers).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(url, body, content_type="application/json", **headers).status_code,
            200,
        )
        payment.refresh_from_db()
        booking.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(payment.event_id, "lab-event-650")
        self.assertEqual(booking.payment_status, Payment.Status.PAID)
        self.assertEqual(LabPayment.objects.filter(event_id="lab-event-650").count(), 1)

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        SITE_URL="https://farm.example.test",
    )
    def test_super_admin_invitation_creates_scoped_non_staff_account(self):
        from django.core import mail

        area = ServiceArea.objects.create(district="Ahmedabad")
        force_login_admin(self.client, self.super_admin)
        response = self.client.post(
            reverse("super_admin_invite"),
            {"email": "invited-admin@example.test", "areas": [str(area.pk)]},
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(len(mail.outbox), 1)
        token = re.search(r"/area-admin/invite/([A-Za-z0-9_-]+)/", mail.outbox[0].body).group(1)
        self.client.logout()
        response = self.client.post(
            reverse("area_admin_invite_accept", kwargs={"token": token}),
            {
                "password": "InvitedStrongPassword987!",
                "password_confirm": "InvitedStrongPassword987!",
            },
        )
        self.assertRedirects(response, reverse("login"))
        invited = User.objects.get(email="invited-admin@example.test")
        self.assertEqual(invited.role, User.Role.AREA_ADMIN)
        self.assertFalse(invited.is_staff)
        self.assertFalse(invited.is_superuser)
        self.assertEqual(list(invited.area_assignments.values_list("area_id", flat=True)), [area.pk])
        self.assertEqual(list(invited.area_assignments.values_list("permissions", flat=True)), [[]])
        self.assertTrue(AdminAuditLog.objects.filter(action="area_admin_created").exists())


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ApprovalWorkflowTests(TestCase):
    def setUp(self):
        self.super_admin = User.objects.create_superuser(
            email="super-admin@example.test",
            password="StrongPassword123!",
        )
        self.area = ServiceArea.objects.create(district="Ahmedabad", pincode="380001")
        self.area_admin = User(
            email="area-admin@example.test",
            role=User.Role.AREA_ADMIN,
            is_active=True,
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
        )
        self.area_admin.set_password("StrongPassword123!")
        self.area_admin.save()
        AreaAdminAssignment.objects.create(
            administrator=self.area_admin,
            area=self.area,
            permissions=["users", "documents", "listings", "orders"],
        )

    @staticmethod
    def login_admin(client, user):
        client.force_login(user)
        session = client.session
        session["admin_otp_verified"] = True
        session.save()

    def make_pending_farmer(self, email="farmer@example.test", district="Ahmedabad"):
        return User.objects.create_user(
            email=email,
            password="StrongPassword123!",
            role=User.Role.FARMER,
            district=district,
            pincode="380001" if district == "Ahmedabad" else "395001",
            email_verified=True,
            account_status=User.AccountStatus.PENDING,
            is_active=False,
        )

    def test_area_admin_approval_blocks_login_until_account_is_approved(self):
        farmer = self.make_pending_farmer()
        response = self.client.post(
            reverse("login"),
            {"email": farmer.email, "password": "StrongPassword123!"},
        )
        self.assertRedirects(response, reverse("account_status"))
        self.assertContains(self.client.get(reverse("account_status")), "Pending approval")

        self.login_admin(self.client, self.area_admin)
        response = self.client.get(reverse("area_admin_user_action", args=[farmer.pk]))
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            reverse("area_admin_user_action", args=[farmer.pk]),
            {"action": "approve", "expected_status": User.AccountStatus.PENDING},
        )
        self.assertRedirects(response, reverse("area_admin_dashboard"))
        farmer.refresh_from_db()
        self.assertTrue(farmer.is_active)
        self.assertEqual(farmer.account_status, User.AccountStatus.APPROVED)
        self.assertTrue(
            AdminAuditLog.objects.filter(actor=self.area_admin, action="user_approve",
                                         target_id=str(farmer.pk)).exists()
        )

    def test_area_admin_cannot_review_users_outside_assigned_areas(self):
        outside_farmer = self.make_pending_farmer("outside@example.test", "Surat")
        self.login_admin(self.client, self.area_admin)
        response = self.client.get(reverse("area_admin_user_action", args=[outside_farmer.pk]))
        self.assertEqual(response.status_code, 404)
        response = self.client.post(
            reverse("area_admin_user_action", args=[outside_farmer.pk]),
            {"action": "approve", "expected_status": User.AccountStatus.PENDING},
        )
        self.assertEqual(response.status_code, 404)
        outside_farmer.refresh_from_db()
        self.assertFalse(outside_farmer.is_active)

    def test_verified_signup_routes_to_area_admin_or_super_admin(self):
        area_response = self.client.post(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            registration_data(
                email="covered-farmer@example.test",
                district="Ahmedabad",
                pincode="380001",
            ),
        )
        self.assertRedirects(area_response, reverse("verify_otp"))
        area_code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        self.client.post(reverse("verify_otp"), {"code": area_code})
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.area_admin,
                message__icontains="waiting for approval",
            ).exists()
        )
        self.assertFalse(
            Notification.objects.filter(
                recipient=self.super_admin,
                message__icontains="waiting for approval",
            ).exists()
        )

        fallback_response = self.client.post(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            registration_data(
                email="uncovered-farmer@example.test",
                district="Surat",
                pincode="395001",
            ),
        )
        self.assertRedirects(fallback_response, reverse("verify_otp"))
        fallback_code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        self.client.post(reverse("verify_otp"), {"code": fallback_code})
        self.assertTrue(
            Notification.objects.filter(
                recipient=self.super_admin,
                message__icontains="waiting for approval",
            ).exists()
        )

    def test_super_admin_cannot_approve_pending_user_covered_by_area_admin(self):
        farmer = self.make_pending_farmer()
        self.login_admin(self.client, self.super_admin)
        response = self.client.post(
            reverse(
                "super_admin_review",
                kwargs={"kind": "user", "object_id": farmer.pk},
            ),
            {"action": "approve", "expected_status": User.AccountStatus.PENDING},
        )
        self.assertEqual(response.status_code, 403)
        farmer.refresh_from_db()
        self.assertEqual(farmer.account_status, User.AccountStatus.PENDING)
        self.assertFalse(farmer.is_active)

    def test_rejection_reason_is_notified_and_login_stays_blocked(self):
        farmer = self.make_pending_farmer()
        self.login_admin(self.client, self.area_admin)
        response = self.client.post(
            reverse("area_admin_user_action", args=[farmer.pk]),
            {
                "action": "reject",
                "reason": "Please provide a readable identity document.",
                "expected_status": User.AccountStatus.PENDING,
            },
        )
        self.assertRedirects(response, reverse("area_admin_dashboard"))
        farmer.refresh_from_db()
        self.assertEqual(farmer.account_status, User.AccountStatus.REJECTED)
        notice = Notification.objects.get(recipient=farmer)
        self.assertIn("Please provide a readable identity document.", notice.message)
        self.assertIn(f"mailto:{settings.SUPPORT_EMAIL}", mail.outbox[-1].body)

        self.client.logout()
        self.assertEqual(self.client.get(reverse("account_status")).status_code, 404)
        response = self.client.post(
            reverse("login"),
            {"email": farmer.email, "password": "StrongPassword123!"},
        )
        self.assertRedirects(response, reverse("verify_otp"))
        self.assertContains(self.client.get(reverse("verify_otp")), "Verify to correct and resubmit")
        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        response = self.client.post(reverse("verify_otp"), {"code": code})
        self.assertRedirects(response, reverse("account_status"))
        status_page = self.client.get(reverse("account_status"))
        self.assertContains(status_page, "Please provide a readable identity document.")
        self.assertContains(status_page, f'href="mailto:{settings.SUPPORT_EMAIL}"')
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_suspension_ends_sessions_and_shows_support_contact(self):
        farmer = User.objects.create_user(
            email="suspended@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            district="Ahmedabad",
            pincode="380001",
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
            is_active=True,
        )
        farmer_client = Client()
        farmer_client.force_login(farmer)
        self.login_admin(self.client, self.area_admin)
        response = self.client.post(
            reverse("area_admin_user_action", args=[farmer.pk]),
            {
                "action": "suspend",
                "reason": "Account review required.",
                "expected_status": User.AccountStatus.APPROVED,
            },
        )
        self.assertRedirects(response, reverse("area_admin_dashboard"))
        revoked_response = farmer_client.get(reverse("dashboard"))
        self.assertEqual(revoked_response.status_code, 302)
        self.assertTrue(revoked_response.url.startswith(reverse("login")))

        self.client.logout()
        response = self.client.post(
            reverse("login"),
            {"email": farmer.email, "password": "StrongPassword123!"},
        )
        self.assertContains(response, "Your account has been suspended")
        self.assertContains(response, f'href="mailto:{settings.SUPPORT_EMAIL}"')
        self.assertIn(f"mailto:{settings.SUPPORT_EMAIL}", mail.outbox[-1].body)

    def test_area_admin_application_requires_otp_and_super_admin_decision(self):
        response = self.client.post(
            reverse("area_admin_apply"),
            {
                "first_name": "Anita",
                "last_name": "Shah",
                "email": "new-area-admin@example.test",
                "phone": "+919876543210",
                "preferred_language": "en",
                "requested_areas": "Ahmedabad, 380001",
                "password": "StrongPassword123!",
                "password_confirm": "StrongPassword123!",
            },
        )
        self.assertRedirects(response, reverse("verify_otp"))
        applicant = User.objects.get(email="new-area-admin@example.test")
        application = AreaAdminApplication.objects.get(user=applicant)
        self.assertEqual(applicant.role, User.Role.AREA_ADMIN)
        self.assertFalse(applicant.is_active)
        self.assertFalse(application.email_verified)

        code = re.search(r"\b(\d{6})\b", mail.outbox[-1].body).group(1)
        response = self.client.post(reverse("verify_otp"), {"code": code})
        self.assertRedirects(response, reverse("area_admin_application_status"))
        applicant.refresh_from_db()
        application.refresh_from_db()
        self.assertFalse(applicant.is_active)
        self.assertTrue(application.email_verified)
        self.assertEqual(application.status, AreaAdminApplication.Status.PENDING)

        self.login_admin(self.client, self.super_admin)
        review_url = reverse(
            "super_admin_review",
            kwargs={"kind": "area-admin-application", "object_id": application.pk},
        )
        response = self.client.get(review_url)
        self.assertEqual(response.status_code, 200)
        response = self.client.post(
            review_url,
            {
                "action": "approve",
                "areas": [str(self.area.pk)],
                "permissions": ["users", "documents"],
            },
        )
        self.assertRedirects(response, reverse("super_admin_dashboard"))
        applicant.refresh_from_db()
        application.refresh_from_db()
        self.assertTrue(applicant.is_active)
        self.assertEqual(applicant.account_status, User.AccountStatus.APPROVED)
        self.assertEqual(application.status, AreaAdminApplication.Status.APPROVED)
        self.assertEqual(
            list(applicant.area_assignments.values_list("permissions", flat=True)),
            [["users", "documents"]],
        )
        self.assertTrue(
            AdminAuditLog.objects.filter(
                actor=self.super_admin,
                action="area_admin_application_approved",
                target_id=str(application.pk),
            ).exists()
        )
        self.assertEqual(self.client.post(review_url, {"action": "approve"}).status_code, 404)

    def test_admin_rejection_requires_a_reason_and_records_decision(self):
        application_user = User(
            email="reject-me@example.test",
            role=User.Role.AREA_ADMIN,
            email_verified=True,
            is_active=False,
            account_status=User.AccountStatus.PENDING,
        )
        application_user.set_password("StrongPassword123!")
        application_user.save()
        application = AreaAdminApplication.objects.create(
            user=application_user,
            email_verified=True,
            requested_areas=[{"district": "Ahmedabad", "pincode": ""}],
        )
        self.login_admin(self.client, self.super_admin)
        review_url = reverse(
            "super_admin_review",
            kwargs={"kind": "area-admin-application", "object_id": application.pk},
        )
        response = self.client.post(review_url, {"action": "reject", "reason": ""})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A reason is required to reject an application.")
        response = self.client.post(
            review_url,
            {"action": "reject", "reason": "Area coverage is full."},
        )
        self.assertRedirects(response, reverse("super_admin_dashboard"))
        application_user.refresh_from_db()
        application.refresh_from_db()
        self.assertEqual(application.status, AreaAdminApplication.Status.REJECTED)
        self.assertEqual(application_user.status_reason, "Area coverage is full.")
        self.assertFalse(application_user.is_active)
        self.assertTrue(
            Notification.objects.filter(
                recipient=application_user,
                message__icontains="Area coverage is full.",
            ).exists()
        )

    def test_area_admin_can_view_area_item_details_but_not_another_area(self):
        owner = User.objects.create_user(
            email="area-item-owner@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            district="Ahmedabad",
            pincode="380001",
        )
        listing = Listing.objects.create(
            seller=owner,
            title="Cotton seed",
            description="Certified seed",
            category=Listing.Category.SEEDS,
            price=Decimal("100"),
            quantity=Decimal("10"),
            district="Ahmedabad",
            status=Listing.Status.PENDING,
            active=False,
        )
        self.login_admin(self.client, self.area_admin)
        response = self.client.get(
            reverse(
                "area_admin_record_detail",
                kwargs={"kind": "listing", "object_id": listing.pk},
            )
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Cotton seed")
        self.assertContains(response, "only the Super Admin can approve")

        listing.district = "Surat"
        owner.district = "Surat"
        owner.pincode = "395001"
        owner.save(update_fields=["district", "pincode"])
        listing.save(update_fields=["district"])
        response = self.client.get(
            reverse(
                "area_admin_record_detail",
                kwargs={"kind": "listing", "object_id": listing.pk},
            )
        )
        self.assertEqual(response.status_code, 404)

    def test_super_admin_dashboard_lists_all_users_products_and_orders(self):
        farmer = User.objects.create_user(
            email="dashboard-farmer@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            district="Ahmedabad",
            account_status=User.AccountStatus.APPROVED,
        )
        buyer = User.objects.create_user(
            email="dashboard-buyer@example.test",
            password="StrongPassword123!",
            role=User.Role.SHOPKEEPER,
            district="Ahmedabad",
            account_status=User.AccountStatus.APPROVED,
        )
        listing = Listing.objects.create(
            seller=farmer,
            title="Approved cotton",
            description="Cotton",
            category=Listing.Category.CROPS,
            price=Decimal("20"),
            quantity=Decimal("5"),
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        order = Order.objects.create(
            listing=listing,
            buyer=buyer,
            seller=farmer,
            quantity=Decimal("1"),
            total=Decimal("20"),
            payment_method=Order.PaymentMethod.COD,
        )
        self.login_admin(self.client, self.super_admin)
        response = self.client.get(reverse("super_admin_dashboard"))
        self.assertContains(response, "dashboard-farmer@example.test")
        self.assertContains(response, "Approved cotton")
        self.assertContains(response, f"Order #{order.pk}")
        order_detail = self.client.get(
            reverse(
                "super_admin_review",
                kwargs={"kind": "order", "object_id": order.pk},
            )
        )
        self.assertEqual(order_detail.status_code, 200)
        self.assertContains(order_detail, "dashboard-buyer@example.test")

    def test_area_admin_cannot_approve_documents_or_listings(self):
        farmer = User.objects.create_user(
            email="document-owner@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            district="Ahmedabad",
            pincode="380001",
        )
        document = VerificationDocument.objects.create(
            user=farmer,
            kind=VerificationDocument.Kind.BUSINESS,
            public_id="private/document",
            resource_type="raw",
            file_format="pdf",
        )
        self.login_admin(self.client, self.area_admin)
        response = self.client.post(
            reverse("area_admin_document_action", args=[document.pk]),
            {"action": "verify"},
        )
        self.assertEqual(response.status_code, 403)
        document.refresh_from_db()
        self.assertEqual(document.status, VerificationDocument.Status.PENDING)

        self.login_admin(self.client, self.super_admin)
        response = self.client.post(
            reverse("super_admin_review", kwargs={"kind": "document", "object_id": document.pk}),
            {"action": "reject", "reason": "Unreadable copy."},
        )
        self.assertRedirects(response, reverse("super_admin_dashboard"))
        document.refresh_from_db()
        self.assertEqual(document.status, VerificationDocument.Status.REJECTED)
        self.assertEqual(document.reviewer, self.super_admin)
        self.assertEqual(document.review_note, "Unreadable copy.")


@override_settings(RAZORPAY_KEY_ID="rzp_test_id", RAZORPAY_KEY_SECRET="test-secret")
class DealerRoleWorkflowTests(TestCase):
    def setUp(self):
        self.farmer = User.objects.create_user(
            email="dealer-buyer@example.test",
            password="StrongPassword123!",
            role=User.Role.FARMER,
            is_active=True,
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
            district="Ahmedabad",
            pincode="380001",
        )
        self.tractor_dealer = User.objects.create_user(
            email="tractor-dealer@example.test",
            password="StrongPassword123!",
            role=User.Role.TRACTOR_DEALER,
            is_active=True,
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
            business_name="Patel Tractors",
            dealer_brands="Mahindra",
            district="Ahmedabad",
            pincode="380001",
        )
        self.equipment_dealer = User.objects.create_user(
            email="equipment-dealer@example.test",
            password="StrongPassword123!",
            role=User.Role.EQUIPMENT_DEALER,
            is_active=True,
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
            business_name="Farm Tools",
            dealer_categories="trolleys",
            district="Ahmedabad",
            pincode="380001",
        )
        VerificationDocument.objects.create(
            user=self.tractor_dealer,
            kind=VerificationDocument.Kind.DEALER_BRAND_AUTH,
            brand_name="Mahindra",
            public_id="private/tractor-dealer/mahindra-auth.pdf",
            resource_type="raw",
            file_format="pdf",
            status=VerificationDocument.Status.VERIFIED,
        )
        VerificationDocument.objects.create(
            user=self.equipment_dealer,
            kind=VerificationDocument.Kind.BUSINESS_REGISTRATION,
            public_id="private/equipment-dealer/business.pdf",
            resource_type="raw",
            file_format="pdf",
            status=VerificationDocument.Status.VERIFIED,
        )

    def test_registration_requires_each_dealer_role_profile(self):
        tractor_form = RegistrationForm(
            registration_data(User.Role.TRACTOR_DEALER),
            role=User.Role.TRACTOR_DEALER,
        )
        equipment_form = RegistrationForm(
            registration_data(User.Role.EQUIPMENT_DEALER, email="equipment-register@example.test"),
            role=User.Role.EQUIPMENT_DEALER,
        )
        self.assertTrue(tractor_form.is_valid(), tractor_form.errors)
        self.assertTrue(equipment_form.is_valid(), equipment_form.errors)
        invalid_form = RegistrationForm(
            registration_data(User.Role.TRACTOR_DEALER, dealer_brands=""),
            role=User.Role.TRACTOR_DEALER,
        )
        self.assertFalse(invalid_form.is_valid())
        self.assertIn("dealer_brands", invalid_form.errors)

    def test_dealers_receive_only_their_dashboard_permission(self):
        self.assertTrue(self.tractor_dealer.has_perm("market.access_tractor_dealer"))
        self.assertFalse(self.tractor_dealer.has_perm("market.access_equipment_dealer"))
        self.assertTrue(self.equipment_dealer.has_perm("market.access_equipment_dealer"))
        self.assertFalse(self.equipment_dealer.has_perm("market.access_tractor_dealer"))
        self.client.force_login(self.tractor_dealer)
        self.assertEqual(
            self.client.get(
                reverse("role_dashboard", kwargs={"role": "tractor-dealer"})
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                reverse("role_dashboard", kwargs={"role": "equipment-dealer"})
            ).status_code,
            403,
        )

    def test_public_dealer_boards_render_without_listings(self):
        self.assertEqual(self.client.get(reverse("tractor_board")).status_code, 200)
        self.assertEqual(self.client.get(reverse("equipment_board")).status_code, 200)

    def test_dealers_can_open_their_listing_forms(self):
        self.client.force_login(self.tractor_dealer)
        self.assertEqual(self.client.get(reverse("tractor_listing_create")).status_code, 200)
        self.client.force_login(self.equipment_dealer)
        self.assertEqual(self.client.get(reverse("equipment_listing_create")).status_code, 200)

    def test_tractor_listing_requires_a_dealer_uploaded_photo(self):
        self.tractor_dealer.service_area = "Ahmedabad"
        self.tractor_dealer.save(update_fields=["service_area"])
        data = {
            "brand": "Mahindra",
            "model_name": "Test 575",
            "horsepower": "45",
            "year": str(timezone.localdate().year),
            "condition": "new",
            "price": "650000",
            "warranty_months": "12",
            "stock": "1",
            "hours_run": "",
            "photos": "[]",
            "video_url": "",
            "district": "Ahmedabad",
            "rc_document_id": "",
            "rc_document_format": "",
            "rc_document_resource_type": "raw",
            "insurance_document_id": "",
            "insurance_document_format": "",
            "insurance_document_resource_type": "raw",
        }
        form = TractorListingForm(data, dealer=self.tractor_dealer)
        self.assertFalse(form.is_valid())
        self.assertIn("photos", form.errors)
        data["photos"] = json.dumps([
            f"https://res.cloudinary.com/demo/image/upload/innovatefarm/{self.tractor_dealer.pk}/dealer-media/tractor.jpg"
        ])
        with patch("market.forms.verify_cloudinary_media_url", return_value=data["photos"]):
            form = TractorListingForm(data, dealer=self.tractor_dealer)
            self.assertTrue(form.is_valid(), form.errors)

    def test_pending_dealer_cannot_create_a_listing(self):
        self.tractor_dealer.account_status = User.AccountStatus.PENDING
        self.tractor_dealer.save(update_fields=["account_status"])
        self.client.force_login(self.tractor_dealer)
        response = self.client.get(reverse("tractor_listing_create"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("account_status"))

    def test_dealer_can_pause_and_restore_approved_stock(self):
        listing = TractorListing.objects.create(
            dealer=self.tractor_dealer,
            brand="Mahindra",
            model_name="Test 575",
            horsepower=45,
            year=2025,
            condition=TractorListing.Condition.NEW,
            price=Decimal("650000"),
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        self.client.force_login(self.tractor_dealer)
        url = reverse(
            "dealer_stock_update",
            kwargs={"kind": "tractor", "listing_id": listing.pk},
        )
        self.client.post(url, {"stock": "0"})
        listing.refresh_from_db()
        self.assertEqual(listing.stock, 0)
        self.assertFalse(listing.active)
        self.client.post(url, {"stock": "3"})
        listing.refresh_from_db()
        self.assertEqual(listing.stock, 3)
        self.assertTrue(listing.active)

    def test_area_administrator_cannot_approve_other_district_dealer_listing(self):
        administrator = User.objects.create(
            email="dealer-area-admin@example.test",
            role=User.Role.AREA_ADMIN,
            is_active=True,
            email_verified=True,
            account_status=User.AccountStatus.APPROVED,
        )
        administrator.set_password("StrongPassword123!")
        administrator.save()
        area = ServiceArea.objects.create(district="Ahmedabad")
        AreaAdminAssignment.objects.create(
            administrator=administrator,
            area=area,
            permissions=["listings"],
        )
        listing = TractorListing.objects.create(
            dealer=self.tractor_dealer,
            brand="Mahindra",
            model_name="Test 575",
            horsepower=45,
            year=2025,
            condition=TractorListing.Condition.NEW,
            price=Decimal("650000"),
            district="Surat",
        )
        force_login_admin(self.client, administrator)
        response = self.client.post(
            reverse(
                "area_admin_dealer_listing_action",
                kwargs={"kind": "tractor", "listing_id": listing.pk},
            ),
            {"action": "approve"},
        )
        self.assertEqual(response.status_code, 403)
        listing.refresh_from_db()
        self.assertEqual(listing.status, Listing.Status.PENDING)

    def test_rental_acceptance_enforces_overlapping_quantity_capacity(self):
        listing = EquipmentListing.objects.create(
            dealer=self.equipment_dealer,
            category=EquipmentListing.Category.TROLLEY,
            brand="Local",
            model_name="Trailer",
            specifications="Farm trailer",
            listing_type=EquipmentListing.ListingType.RENT,
            price=Decimal("1000"),
            stock=2,
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        now = timezone.now()
        accepted = EquipmentOrder.objects.create(
            listing=listing,
            buyer=self.farmer,
            quantity=2,
            rental_start=now + timedelta(days=3),
            rental_end=now + timedelta(days=5),
            status=EquipmentOrder.Status.ACCEPTED,
        )
        overlapping = EquipmentOrder.objects.create(
            listing=listing,
            buyer=self.farmer,
            quantity=1,
            rental_start=accepted.rental_start + timedelta(hours=1),
            rental_end=accepted.rental_end + timedelta(days=1),
        )
        self.client.force_login(self.equipment_dealer)
        response = self.client.post(
            reverse("equipment_order_action", kwargs={"order_id": overlapping.pk}),
            {"action": "accept"},
        )
        self.assertEqual(response.status_code, 302)
        overlapping.refresh_from_db()
        self.assertEqual(overlapping.status, EquipmentOrder.Status.REQUESTED)

    def test_non_overlapping_rental_can_be_accepted(self):
        listing = EquipmentListing.objects.create(
            dealer=self.equipment_dealer,
            category=EquipmentListing.Category.TROLLEY,
            brand="Local",
            model_name="Trailer",
            specifications="Farm trailer",
            listing_type=EquipmentListing.ListingType.RENT,
            price=Decimal("1000"),
            stock=1,
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        order = EquipmentOrder.objects.create(
            listing=listing,
            buyer=self.farmer,
            quantity=1,
            rental_start=timezone.now() + timedelta(days=3),
            rental_end=timezone.now() + timedelta(days=5),
        )
        self.client.force_login(self.equipment_dealer)
        response = self.client.post(
            reverse("equipment_order_action", kwargs={"order_id": order.pk}),
            {"action": "accept"},
        )
        self.assertEqual(response.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, EquipmentOrder.Status.ACCEPTED)

    def test_tractor_contact_is_hidden_until_dealer_accepts(self):
        self.farmer.phone = "+919876543219"
        self.farmer.save(update_fields=["phone"])
        listing = TractorListing.objects.create(
            dealer=self.tractor_dealer,
            brand="Mahindra",
            model_name="Test 575",
            horsepower=45,
            year=2025,
            condition=TractorListing.Condition.NEW,
            price=Decimal("650000"),
            district="Ahmedabad",
        )
        enquiry = TractorEnquiry.objects.create(
            listing=listing,
            farmer=self.farmer,
            request_type=TractorEnquiry.RequestType.ENQUIRY,
        )
        self.client.force_login(self.tractor_dealer)
        enquiry.status = TractorEnquiry.Status.EXPIRED
        enquiry.save(update_fields=["status"])
        response = self.client.get(
            reverse("role_dashboard", kwargs={"role": "tractor-dealer"})
        )
        self.assertNotContains(response, self.farmer.phone)
        enquiry.status = TractorEnquiry.Status.ACCEPTED
        enquiry.save(update_fields=["status"])
        response = self.client.get(
            reverse("role_dashboard", kwargs={"role": "tractor-dealer"})
        )
        self.assertContains(response, self.farmer.phone)

    def test_expired_tractor_enquiry_cannot_be_accepted(self):
        listing = TractorListing.objects.create(
            dealer=self.tractor_dealer,
            brand="Mahindra",
            model_name="Test 575",
            horsepower=45,
            year=2025,
            condition=TractorListing.Condition.NEW,
            price=Decimal("650000"),
            district="Ahmedabad",
        )
        enquiry = TractorEnquiry.objects.create(
            listing=listing,
            farmer=self.farmer,
            request_type=TractorEnquiry.RequestType.ENQUIRY,
            expires_at=timezone.now() - timedelta(seconds=1),
        )
        self.client.force_login(self.tractor_dealer)
        self.client.post(
            reverse("tractor_enquiry_action", kwargs={"enquiry_id": enquiry.pk}),
            {"action": "accept"},
        )
        enquiry.refresh_from_db()
        self.assertEqual(enquiry.status, TractorEnquiry.Status.EXPIRED)

    def test_dealer_invoice_is_limited_to_the_two_parties(self):
        listing = TractorListing.objects.create(
            dealer=self.tractor_dealer,
            brand="Mahindra",
            model_name="Test 575",
            horsepower=45,
            year=2025,
            condition=TractorListing.Condition.NEW,
            price=Decimal("650000"),
            district="Ahmedabad",
        )
        enquiry = TractorEnquiry.objects.create(
            listing=listing,
            farmer=self.farmer,
            request_type=TractorEnquiry.RequestType.QUOTATION,
            quoted_price=Decimal("640000"),
            booking_deposit=Decimal("5000"),
            status=TractorEnquiry.Status.BOOKED,
        )
        invoice_url = reverse(
            "dealer_invoice",
            kwargs={"kind": "tractor", "object_id": enquiry.pk},
        )
        self.client.force_login(self.farmer)
        self.assertEqual(self.client.get(invoice_url).status_code, 200)
        self.client.force_login(self.equipment_dealer)
        self.assertEqual(self.client.get(invoice_url).status_code, 403)


@override_settings(RAZORPAY_KEY_ID="rzp_test_id", RAZORPAY_KEY_SECRET="test-secret")
class PaymentTests(TestCase):
    def setUp(self):
        seller = User.objects.create_user(
            email="seller@example.test", password="StrongPassword123!", role=User.Role.FARMER
        )
        buyer = User.objects.create_user(
            email="buyer@example.test", password="StrongPassword123!", role=User.Role.SHOPKEEPER
        )
        self.order = Order.objects.create(
            listing=Listing.objects.create(
                seller=seller,
                title="Payment wheat",
                description="Wheat",
                category=Listing.Category.CROPS,
                price=Decimal("12.34"),
                quantity=Decimal("10"),
                unit="kg",
                district="Surat",
            ),
            buyer=buyer,
            seller=seller,
            quantity=Decimal("1"),
            total=Decimal("12.34"),
            payment_method=Order.PaymentMethod.RAZORPAY,
        )

    @patch("market.services.razorpay.Client")
    def test_gateway_order_amount_is_calculated_from_saved_order(self, client_class):
        client_class.return_value.order.create.return_value = {"id": "order_gateway_1"}
        payment = create_razorpay_order(self.order)
        client_class.return_value.order.create.assert_called_once_with(
            {
                "amount": 1234,
                "currency": "INR",
                "receipt": f"order-{self.order.pk}",
                "notes": {"order_id": str(self.order.pk)},
            }
        )
        self.assertEqual(payment.amount, self.order.total)

    @override_settings(RAZORPAY_WEBHOOK_SECRET="webhook-secret")
    def test_signed_webhook_is_idempotent_and_checks_amount(self):
        payment = Payment.objects.create(
            order=self.order,
            gateway_order_id="order_server_1",
            amount=self.order.total,
        )
        body = json.dumps(
            {
                "event": "payment.captured",
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "pay_server_1",
                            "order_id": "order_server_1",
                            "amount": 1234,
                        }
                    }
                },
            }
        ).encode()
        signature = hmac.new(b"webhook-secret", body, hashlib.sha256).hexdigest()
        headers = {
            "HTTP_X_RAZORPAY_SIGNATURE": signature,
            "HTTP_X_RAZORPAY_EVENT_ID": "evt_1",
        }
        url = reverse("razorpay_webhook")
        self.assertEqual(self.client.post(url, body, content_type="application/json", **headers).status_code, 200)
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.PAID)
        self.assertEqual(payment.gateway_payment_id, "pay_server_1")
        self.assertEqual(self.client.post(url, body, content_type="application/json", **headers).status_code, 200)
        self.assertEqual(Payment.objects.filter(event_id="evt_1").count(), 1)

    @override_settings(RAZORPAY_WEBHOOK_SECRET="webhook-secret")
    def test_webhook_rejects_invalid_signature(self):
        response = self.client.post(
            reverse("razorpay_webhook"),
            b'{"event":"payment.captured"}',
            content_type="application/json",
            HTTP_X_RAZORPAY_SIGNATURE="invalid",
        )
        self.assertEqual(response.status_code, 400)

    def test_failed_payment_and_refund_status_are_recorded(self):
        payment = Payment.objects.create(
            order=self.order,
            gateway_order_id="order_failed_1",
            gateway_payment_id="pay_failed_1",
            amount=self.order.total,
            status=Payment.Status.REFUND_PENDING,
        )
        refund = OrderRefund.objects.create(
            payment=payment,
            amount=payment.amount,
            reason="Order cancelled",
        )
        process_razorpay_webhook(
            {
                "event_id": "failed-event",
                "event": "payment.failed",
                "payload": {
                    "payment": {
                        "entity": {
                            "id": "pay_failed_1",
                            "order_id": "order_failed_1",
                        }
                    }
                },
            }
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.FAILED)
        process_razorpay_webhook(
            {
                "event_id": "refund-event",
                "event": "refund.processed",
                "payload": {
                    "refund": {
                        "entity": {
                            "id": "refund_failed_test_1",
                            "payment_id": "pay_failed_1",
                        }
                    }
                },
            }
        )
        payment.refresh_from_db()
        self.assertEqual(payment.status, Payment.Status.REFUNDED)
        refund.refresh_from_db()
        self.assertEqual(refund.status, OrderRefund.Status.PROCESSED)


@override_settings(SECURE_SSL_REDIRECT=False)
class SignedInNavigationTests(TestCase):
    expected_navigation = {
        User.Role.FARMER: {
            "marketplace", "tractor_board", "equipment_board", "job_board",
            "vehicle_board", "driver_board", "lab_board", "bulk_board",
        },
        User.Role.SHOPKEEPER: {"marketplace"},
        User.Role.PHARMA: {"marketplace"},
        User.Role.COMPANY: {"marketplace", "bulk_board"},
        User.Role.WORKER: {"job_board"},
        User.Role.DELIVERY: set(),
        User.Role.VEHICLE: {"vehicle_board", "driver_board"},
        User.Role.DRIVER: set(),
        User.Role.LAB_OWNER: {"lab_board"},
        User.Role.TRACTOR_DEALER: {"tractor_board"},
        User.Role.EQUIPMENT_DEALER: {"equipment_board"},
        User.Role.AREA_ADMIN: set(),
        User.Role.ADMIN: {
            "marketplace", "tractor_board", "equipment_board", "job_board",
            "vehicle_board", "driver_board", "lab_board", "bulk_board",
        },
    }

    def create_role_user(self, role, status=User.AccountStatus.APPROVED):
        user = User(
            email=f"{role}-{status}@navigation.example.test",
            role=role,
            is_active=True,
            email_verified=True,
            account_status=status,
        )
        if role == User.Role.ADMIN:
            return User.objects.create_superuser(
                email=f"{role}-{status}@navigation.example.test",
                password="StrongPassword123!",
            )
        if role == User.Role.AREA_ADMIN:
            user.set_password("StrongPassword123!")
            user.save()
        else:
            user = User.objects.create_user(
                email=f"{role}-{status}@navigation.example.test",
                password="StrongPassword123!",
                role=role,
                is_active=True,
                email_verified=True,
                account_status=status,
            )
        return user

    def test_visitors_see_public_browsing_and_registration_navigation(self):
        response = self.client.get(reverse("home"))
        self.assertEqual(response.status_code, 200)
        navigation = response.content.decode().split('<nav class="top-nav"', 1)[1].split("</nav>", 1)[0]
        for name in (
            "home", "marketplace", "tractor_board", "equipment_board", "job_board",
            "vehicle_board", "driver_board", "lab_board", "bulk_board", "login",
            "register_roles",
        ):
            self.assertIn(f'href="{reverse(name)}"', navigation)
        self.assertContains(response, "Join your community")
        self.assertContains(response, "Choose your role")
        self.assertContains(response, "Get started")
        self.assertNotContains(self.client.get(reverse("tractor_board")), "Browse equipment and tools")
        self.assertNotContains(self.client.get(reverse("equipment_board")), "Browse tractors")

    def test_hamburger_menu_contains_navigation_and_post_forms_accessibly(self):
        response = self.client.get(reverse("marketplace"))
        self.assertContains(response, 'aria-controls="site-menu"')
        self.assertContains(response, 'aria-expanded="false"')
        self.assertContains(response, 'data-menu-toggle')
        self.assertContains(response, 'id="site-menu"')
        self.assertContains(response, 'aria-hidden="true" inert hidden')
        self.assertContains(response, 'action="/i18n/setlang/" method="post"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, 'aria-current="page"')
        self.assertNotContains(response, 'class="mobile-dock"')
        header = response.content.decode().split("</header>", 1)[0]
        self.assertIn("InnovateFarmEasy360", header)
        self.assertIn("data-menu-toggle", header)
        self.assertNotIn("class=\"top-nav\"", header)

    def test_each_role_sees_only_permission_based_navigation(self):
        for role, expected in self.expected_navigation.items():
            with self.subTest(role=role):
                user = self.create_role_user(role)
                self.client.force_login(user)
                response = self.client.get(reverse("home"))
                self.assertEqual(response.status_code, 200)
                navigation = response.content.decode().split('<nav class="top-nav"', 1)[1].split("</nav>", 1)[0]
                actual = {
                    name
                    for name in self.expected_navigation[User.Role.FARMER]
                    if f'href="{reverse(name)}"' in navigation
                }
                self.assertEqual(actual, expected)
                self.assertIn(f'href="{reverse("dashboard")}"', navigation)
                self.assertIn(f'href="{reverse("complaint_create")}"', navigation)
                self.assertIn(f'href="{reverse("notifications")}"', navigation)
                self.assertIn(f'action="{reverse("logout")}"', navigation)
                for phrase in (
                    "Join your community", "Choose your role", "Get started",
                    "Be the first to list", "Create a free account",
                ):
                    self.assertNotContains(response, phrase)
                self.assertContains(response, "Go to my dashboard")
                self.client.logout()

    def test_authenticated_auth_pages_redirect_approved_and_pending_users(self):
        auth_urls = (
            reverse("register_roles"),
            reverse("register", kwargs={"role": User.Role.FARMER}),
            reverse("login"),
            reverse("verify_otp"),
            reverse("verify_otp_alias"),
        )
        for status, destination in (
            (User.AccountStatus.APPROVED, reverse("dashboard")),
            (User.AccountStatus.PENDING, reverse("account_status")),
        ):
            with self.subTest(status=status):
                user = self.create_role_user(User.Role.FARMER, status)
                for url in auth_urls:
                    with self.subTest(url=url, method="GET"):
                        self.client.force_login(user)
                        response = self.client.get(url)
                        self.assertEqual(response.status_code, 302)
                        self.assertEqual(response.url, destination)
                    with self.subTest(url=url, method="POST"):
                        self.client.force_login(user)
                        response = self.client.post(url, {})
                        self.assertEqual(response.status_code, 302)
                        self.assertEqual(response.url, destination)
                self.assertEqual(self.client.get(destination, follow=True).status_code, 200)
                self.client.logout()

    def test_authenticated_pages_are_marked_not_cacheable(self):
        user = self.create_role_user(User.Role.FARMER)
        self.client.force_login(user)
        response = self.client.get(reverse("account_profile"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Cache-Control"],
            "no-store, no-cache, must-revalidate, max-age=0",
        )
        self.assertEqual(response["Pragma"], "no-cache")
        self.assertEqual(response["Expires"], "0")
        logout_response = self.client.post(reverse("logout"))
        self.assertEqual(logout_response["Cache-Control"], "no-store, no-cache, must-revalidate, max-age=0")
        protected = self.client.get(reverse("account_profile"))
        self.assertEqual(protected.status_code, 302)
        self.assertEqual(protected.url.split("?", 1)[0], reverse("login"))

    def test_photo_upload_controls_replace_profile_photo_url_inputs(self):
        registration = self.client.get(reverse("register", kwargs={"role": User.Role.FARMER}))
        self.assertContains(registration, 'data-profile-photo-upload')
        self.assertContains(registration, 'data-profile-photo-file')
        self.assertNotContains(registration, "Profile photo url")
        user = self.create_role_user(User.Role.FARMER)
        self.client.force_login(user)
        profile = self.client.get(reverse("account_profile"))
        self.assertContains(profile, 'data-profile-photo-upload')
        self.assertContains(profile, 'data-profile-photo-file')
        self.assertNotContains(profile, "Profile photo url")

    @patch(
        "market.views.create_profile_photo_signature",
        return_value={"cloud_name": "demo", "signature": "signed"},
    )
    def test_signed_in_user_can_request_a_profile_photo_upload_signature(self, create_signature):
        user = self.create_role_user(User.Role.WORKER, User.AccountStatus.PENDING)
        session = self.client.session
        session["account_review_user_id"] = user.pk
        session.save()
        response = self.client.post(reverse("profile_photo_upload_signature"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["signature"], "signed")
        create_signature.assert_called_once_with(user)

    @patch("market.views.validate_profile_photo_url")
    @patch("market.views.issue_otp")
    def test_registration_accepts_only_a_verified_uploaded_profile_photo(
        self, issue_code, validate_photo
    ):
        self.client.get(reverse("register", kwargs={"role": User.Role.FARMER}))
        photo_url = "https://res.cloudinary.com/demo/image/upload/innovatefarmeasy360/registrations/test/profile/photo.png"
        response = self.client.post(
            reverse("register", kwargs={"role": User.Role.FARMER}),
            registration_data(profile_photo_url=photo_url),
        )
        self.assertRedirects(response, reverse("verify_otp"))
        user = User.objects.get(email="member@example.test")
        self.assertEqual(user.profile_photo_url, photo_url)
        validate_photo.assert_called_once()
        issue_code.assert_called_once()


class AccountPagesTests(TestCase):
    def create_account(self, role, email=None, **extra):
        email = email or f"{role}@account.example.test"
        values = {
            "email": email,
            "password": "StrongPassword123!",
            "role": role,
            "is_active": True,
            "email_verified": True,
            "account_status": User.AccountStatus.APPROVED,
        }
        values.update(extra)
        if role == User.Role.ADMIN:
            return User.objects.create_superuser(email=email, password=values["password"])
        if role == User.Role.AREA_ADMIN:
            administrator = User(email=email, role=role, is_active=True, email_verified=True)
            administrator.set_password(values["password"])
            administrator.save()
            return administrator
        return User.objects.create_user(**values)

    def test_profile_page_contains_only_common_and_selected_role_fields(self):
        farmer = self.create_account(User.Role.FARMER, "farmer-profile@account.example.test")
        company = self.create_account(
            User.Role.COMPANY,
            "company-profile@account.example.test",
            gstin="27AAAAA0000A1Z5",
        )

        self.client.force_login(farmer)
        response = self.client.get(reverse("account_profile"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Farm location")
        self.assertNotContains(response, "Business name")

        self.client.force_login(company)
        response = self.client.get(reverse("account_profile"))
        self.assertContains(response, "Business name")
        self.assertContains(response, "GSTIN")
        self.assertNotContains(response, "Farm location")
        self.assertRedirects(
            self.client.get(reverse("legacy_account_profile")),
            reverse("account_profile"),
            status_code=301,
        )

        pharma = self.create_account(User.Role.PHARMA, "pharma-profile@account.example.test")
        self.client.force_login(pharma)
        response = self.client.get(reverse("account_profile"))
        self.assertNotContains(response, 'name="licence_expiry"')

    @override_settings(CLOUDINARY_URL="")
    def test_all_account_pages_are_safe_for_every_role_without_records_or_cloudinary(self):
        routes = (
            ("account_profile", {User.Role.ADMIN: 200, User.Role.AREA_ADMIN: 200}),
            ("account_documents", {User.Role.ADMIN: 403, User.Role.AREA_ADMIN: 403}),
            ("account_payout", {User.Role.ADMIN: 403, User.Role.AREA_ADMIN: 403}),
            ("account_payments", {User.Role.ADMIN: 200, User.Role.AREA_ADMIN: 200}),
            ("account_security", {User.Role.ADMIN: 200, User.Role.AREA_ADMIN: 200}),
        )
        for role, _label in User.Role.choices:
            with self.subTest(role=role):
                user = self.create_account(role, f"all-pages-{role}@account.example.test")
                self.client.force_login(user)
                for route_name, administrative_statuses in routes:
                    with self.subTest(route=route_name):
                        response = self.client.get(reverse(route_name))
                        self.assertLess(response.status_code, 500)
                        expected_status = administrative_statuses.get(role, 200)
                        self.assertEqual(response.status_code, expected_status)
                        if route_name == "account_documents" and role not in {
                            User.Role.ADMIN,
                            User.Role.AREA_ADMIN,
                        }:
                            self.assertContains(response, "Cloudinary is not configured")
                        if route_name == "account_profile":
                            self.assertContains(response, "Cloudinary is not configured")

    @override_settings(CLOUDINARY_URL="")
    def test_missing_cloudinary_upload_signatures_return_friendly_service_errors(self):
        farmer = self.create_account(User.Role.FARMER, "no-cloudinary@account.example.test")
        self.client.force_login(farmer)

        for route_name in ("document_upload_signature", "profile_photo_upload_signature"):
            with self.subTest(route=route_name):
                response = self.client.post(reverse(route_name))
                self.assertEqual(response.status_code, 503)
                self.assertIn("Cloudinary", response.json()["error"])

    def test_short_account_routes_and_legacy_redirects_do_not_overlap_payment_actions(self):
        expected_paths = {
            "account_profile": "/profile/",
            "account_documents": "/documents/",
            "account_payout": "/payout/",
            "account_payments": "/payments/",
            "account_security": "/security/",
        }
        legacy_names = {
            "account_profile": "legacy_account_profile",
            "account_documents": "legacy_account_documents",
            "account_payout": "legacy_account_payout",
            "account_payments": "legacy_account_payments",
            "account_security": "legacy_account_security",
        }
        for route_name, expected_path in expected_paths.items():
            with self.subTest(route=route_name):
                self.assertEqual(reverse(route_name), expected_path)
                response = self.client.get(reverse(legacy_names[route_name]))
                self.assertEqual(response.status_code, 301)
                self.assertEqual(response["Location"], expected_path)
        self.assertEqual(reverse("payment_verify", args=[12]), "/payments/12/verify/")
        self.assertEqual(reverse("razorpay_webhook"), "/payments/razorpay/webhook/")

    def test_account_links_are_in_the_hamburger_menu_once_with_role_gating_and_active_state(self):
        account_routes = {
            "account_profile": "/profile/",
            "account_documents": "/documents/",
            "account_payout": "/payout/",
            "account_payments": "/payments/",
            "account_security": "/security/",
        }
        document_roles = {role for role, kinds in ROLE_DOCUMENT_KINDS.items() if kinds}
        payout_roles = {
            User.Role.FARMER,
            User.Role.SHOPKEEPER,
            User.Role.PHARMA,
            User.Role.COMPANY,
            User.Role.WORKER,
            User.Role.DELIVERY,
            User.Role.VEHICLE,
            User.Role.DRIVER,
            User.Role.LAB_OWNER,
            User.Role.TRACTOR_DEALER,
            User.Role.EQUIPMENT_DEALER,
        }
        for role, _label in User.Role.choices:
            with self.subTest(role=role):
                user = self.create_account(role, f"account-menu-{role}@account.example.test")
                self.client.force_login(user)
                response = self.client.get(reverse("account_profile"))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, '<h2 id="account-menu-heading">My account</h2>')
                self.assertNotContains(response, 'class="account-tabs"')
                expected_routes = {
                    "account_profile",
                    "account_payments",
                    "account_security",
                }
                if role in document_roles:
                    expected_routes.add("account_documents")
                if role in payout_roles:
                    expected_routes.add("account_payout")
                for route_name, path in account_routes.items():
                    with self.subTest(route=route_name):
                        link = f'href="{path}"'
                        self.assertEqual(response.content.decode().count(link), int(route_name in expected_routes))
                self.client.logout()

        user = self.create_account(User.Role.FARMER, "account-menu-active@account.example.test")
        self.client.force_login(user)
        for route_name, path in account_routes.items():
            with self.subTest(active_route=route_name):
                response = self.client.get(reverse(route_name))
                self.assertContains(response, f'<a href="{path}" aria-current="page">')
                self.assertNotContains(response, 'class="account-tabs"')

        self.client.logout()
        response = self.client.get(reverse("home"))
        self.assertNotContains(response, "My account")
        for path in account_routes.values():
            self.assertNotContains(response, f'href="{path}"')

    @override_settings(DEBUG=True)
    @patch("market.views._account_documents_for_user", side_effect=RuntimeError("account page failure"))
    def test_development_logs_full_account_page_tracebacks(self, _document_rows):
        farmer = self.create_account(User.Role.FARMER, "development-log@account.example.test")
        self.client.force_login(farmer)
        self.client.raise_request_exception = False

        with self.assertLogs("django.request", level="ERROR") as captured:
            response = self.client.get(reverse("account_documents"))

        self.assertEqual(response.status_code, 500)
        self.assertIn("Traceback", captured.output[0])
        self.assertIn("account page failure", captured.output[0])

    def test_document_choices_are_limited_for_every_public_role(self):
        expected = {
            User.Role.FARMER: {VerificationDocument.Kind.LAND_RECORD},
            User.Role.SHOPKEEPER: {
                VerificationDocument.Kind.SHOP_LICENCE,
                VerificationDocument.Kind.GST_CERTIFICATE,
            },
            User.Role.PHARMA: {VerificationDocument.Kind.PHARMACY_LICENCE},
            User.Role.COMPANY: {
                VerificationDocument.Kind.BUSINESS_REGISTRATION,
                VerificationDocument.Kind.GST_CERTIFICATE,
                VerificationDocument.Kind.AUTHORISATION,
            },
            User.Role.WORKER: set(),
            User.Role.DELIVERY: {
                VerificationDocument.Kind.DRIVING_LICENCE,
                VerificationDocument.Kind.VEHICLE_RC,
                VerificationDocument.Kind.VEHICLE_INSURANCE,
            },
            User.Role.VEHICLE: {
                VerificationDocument.Kind.VEHICLE_RC,
                VerificationDocument.Kind.VEHICLE_INSURANCE,
                VerificationDocument.Kind.VEHICLE_PUC,
            },
            User.Role.DRIVER: {VerificationDocument.Kind.DRIVING_LICENCE},
            User.Role.LAB_OWNER: {VerificationDocument.Kind.ACCREDITATION},
            User.Role.TRACTOR_DEALER: {
                VerificationDocument.Kind.DEALER_BRAND_AUTH,
                VerificationDocument.Kind.GST_CERTIFICATE,
            },
            User.Role.EQUIPMENT_DEALER: {
                VerificationDocument.Kind.BUSINESS_REGISTRATION,
                VerificationDocument.Kind.GST_CERTIFICATE,
            },
        }
        for role, expected_kinds in expected.items():
            with self.subTest(role=role):
                account_fields = {}
                if role in {
                    User.Role.SHOPKEEPER,
                    User.Role.TRACTOR_DEALER,
                    User.Role.EQUIPMENT_DEALER,
                }:
                    account_fields["gstin"] = "27AAAAA0000A1Z5"
                if role == User.Role.DELIVERY:
                    account_fields.update(
                        delivery_vehicle_type="Two-wheeler",
                        delivery_vehicle_number="GJ01AB1234",
                    )
                if role == User.Role.TRACTOR_DEALER:
                    account_fields["dealer_brands"] = "Mahindra"
                user = self.create_account(role, f"{role}@docs.example.test", **account_fields)
                if role == User.Role.VEHICLE:
                    Vehicle.objects.create(
                        owner=user,
                        vehicle_type="Truck",
                        registration_number="GJ01AA1234",
                        capacity_kg=1000,
                        rate_per_km=10,
                        district="Ahmedabad",
                    )
                self.client.force_login(user)
                response = self.client.get(reverse("account_documents"))
                self.assertEqual(response.status_code, 200)
                form = response.context["document_form"]
                actual_kinds = {value for value, _label in form.fields["kind"].choices if value}
                self.assertEqual(actual_kinds, expected_kinds)
                if role == User.Role.WORKER:
                    self.assertEqual(
                        self.client.post(reverse("document_upload_signature")).status_code,
                        403,
                    )
                if role == User.Role.VEHICLE:
                    self.assertEqual(
                        set(form.fields["vehicle"].queryset.values_list("owner_id", flat=True)),
                        {user.pk},
                    )

        for role in (User.Role.ADMIN, User.Role.AREA_ADMIN):
            with self.subTest(role=role):
                self.client.force_login(self.create_account(role))
                self.assertEqual(self.client.get(reverse("account_documents")).status_code, 403)
                self.assertEqual(self.client.get(reverse("account_payout")).status_code, 403)

    def test_server_rejects_another_role_document_and_another_users_vehicle(self):
        farmer = self.create_account(User.Role.FARMER, "invalid-kind@account.example.test")
        self.client.force_login(farmer)
        response = self.client.post(
            reverse("document_submit"),
            {
                "kind": VerificationDocument.Kind.PHARMACY_LICENCE,
                "public_id": f"innovatefarm/verification/{farmer.pk}/invalid.pdf",
                "resource_type": "raw",
                "file_format": "pdf",
                "expires_on": (timezone.localdate() + timedelta(days=30)).isoformat(),
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(farmer.verification_documents.exists())

        owner = self.create_account(User.Role.VEHICLE, "vehicle-owner@account.example.test")
        other_owner = self.create_account(User.Role.VEHICLE, "other-vehicle-owner@account.example.test")
        foreign_vehicle = Vehicle.objects.create(
            owner=other_owner,
            vehicle_type="Truck",
            registration_number="GJ01BB1234",
            capacity_kg=1000,
            rate_per_km=10,
            district="Ahmedabad",
        )
        form = VerificationDocumentForm(
            data={
                "kind": VerificationDocument.Kind.VEHICLE_RC,
                "vehicle": foreign_vehicle.pk,
                "public_id": f"innovatefarm/verification/{owner.pk}/rc.pdf",
                "resource_type": "raw",
                "file_format": "pdf",
            },
            user=owner,
        )
        self.assertFalse(form.is_valid())
        self.assertIn("vehicle", form.errors)

    def test_vehicle_owner_can_submit_account_documents_before_first_vehicle(self):
        owner = self.create_account(User.Role.VEHICLE, "vehicle-without-listing@account.example.test")
        self.client.force_login(owner)
        response = self.client.get(reverse("account_documents"))
        self.assertContains(response, "Account vehicle registration")
        self.assertContains(response, "Leave this blank to submit documents before adding your first vehicle.")
        self.assertContains(response, reverse("vehicle_create"))
        self.assertContains(response, "data-cloudinary-document-upload")

    def test_document_status_includes_rejection_reason_and_expiration(self):
        farmer = self.create_account(User.Role.FARMER, "document-status@account.example.test")
        document = VerificationDocument.objects.create(
            user=farmer,
            kind=VerificationDocument.Kind.LAND_RECORD,
            public_id=f"innovatefarm/verification/{farmer.pk}/land-record",
            resource_type="raw",
            file_format="pdf",
            status=VerificationDocument.Status.REJECTED,
            review_note="The name does not match the account.",
        )
        self.client.force_login(farmer)
        response = self.client.get(reverse("account_documents"))
        self.assertContains(response, "Rejected")
        self.assertContains(response, "The name does not match the account.")

        document.status = VerificationDocument.Status.VERIFIED
        document.expires_on = timezone.localdate() - timedelta(days=1)
        document.save(update_fields=["status", "expires_on"])
        response = self.client.get(reverse("account_documents"))
        self.assertContains(response, "Expired")

    @override_settings(
        EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
        EMAIL_HOST_USER="notifications@example.test",
    )
    def test_payout_change_requires_password_encrypts_values_and_sends_notice(self):
        farmer = self.create_account(User.Role.FARMER, "payout@account.example.test")
        self.client.force_login(farmer)
        payout_values = {
            "bank_account_name": "Asha Patel",
            "bank_account_number": "123456789012",
            "ifsc_code": "ABCD0123456",
            "current_password": "wrong-password",
        }
        response = self.client.post(reverse("account_payout"), payout_values)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(PayoutDetails.objects.filter(user=farmer).exists())
        self.assertEqual(len(mail.outbox), 0)

        payout_values["current_password"] = "StrongPassword123!"
        response = self.client.post(reverse("account_payout"), payout_values)
        self.assertRedirects(response, reverse("account_payout"))
        payout = PayoutDetails.objects.get(user=farmer)
        self.assertNotIn("123456789012", payout.bank_details_encrypted)
        self.assertEqual(payout.bank_account_mask, "****9012")
        self.assertEqual(farmer.notifications.count(), 1)
        self.assertEqual(mail.outbox[-1].to, [farmer.email])

    def test_payment_history_is_limited_to_the_signed_in_users_records(self):
        buyer = self.create_account(User.Role.FARMER, "buyer@account.example.test")
        other_buyer = self.create_account(User.Role.FARMER, "other-buyer@account.example.test")
        seller = self.create_account(User.Role.SHOPKEEPER, "seller@account.example.test")
        own_listing = Listing.objects.create(
            seller=seller,
            title="Own purchase",
            description="Own",
            category=Listing.Category.CROPS,
            price=Decimal("10"),
            quantity=Decimal("20"),
            unit="kg",
            district="Ahmedabad",
        )
        other_listing = Listing.objects.create(
            seller=seller,
            title="Other purchase",
            description="Other",
            category=Listing.Category.CROPS,
            price=Decimal("10"),
            quantity=Decimal("20"),
            unit="kg",
            district="Ahmedabad",
        )
        own_order = Order.objects.create(
            listing=own_listing,
            buyer=buyer,
            seller=seller,
            quantity=Decimal("1"),
            total=Decimal("10"),
            payment_method=Order.PaymentMethod.COD,
        )
        Order.objects.create(
            listing=other_listing,
            buyer=other_buyer,
            seller=seller,
            quantity=Decimal("1"),
            total=Decimal("10"),
            payment_method=Order.PaymentMethod.COD,
        )
        self.client.force_login(buyer)
        response = self.client.get(reverse("account_payments"))
        self.assertEqual(list(response.context["purchases"].values_list("pk", flat=True)), [own_order.pk])
        self.assertNotContains(response, "Other purchase")

    def test_password_change_uses_django_password_validation(self):
        user = self.create_account(User.Role.WORKER, "security@account.example.test")
        self.client.force_login(user)
        response = self.client.post(
            reverse("account_security"),
            {
                "old_password": "StrongPassword123!",
                "new_password1": "EvenStrongerPassword456!",
                "new_password2": "EvenStrongerPassword456!",
            },
        )
        self.assertRedirects(response, reverse("account_security"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("EvenStrongerPassword456!"))

    def test_account_documents_page_uses_hindi_and_gujarati_catalogs(self):
        farmer = self.create_account(User.Role.FARMER, "translated-account@account.example.test")
        self.client.force_login(farmer)
        for language, translated_title in (
            ("hi", "खाते के दस्तावेज़"),
            ("gu", "એકાઉન્ટ દસ્તાવેજો"),
        ):
            with self.subTest(language=language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse("account_documents"))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, translated_title)
                self.assertContains(
                    response,
                    "मेरा खाता" if language == "hi" else "મારું એકાઉન્ટ",
                )
                response = self.client.get(reverse("account_security"))
                self.assertContains(
                    response,
                    "आपके पासवर्ड में कम से कम 10 अक्षर होने चाहिए।"
                    if language == "hi"
                    else "તમારા પાસવર્ડમાં ઓછામાં ઓછા 10 અક્ષરો હોવા જોઈએ.",
                )
                self.assertNotContains(response, "Your password must contain at least 10 characters.")

    def test_delivery_partner_cannot_go_available_or_accept_work_without_approved_current_licence(self):
        partner = self.create_account(
            User.Role.DELIVERY,
            "delivery-license@account.example.test",
            service_area="Ahmedabad",
        )
        self.client.force_login(partner)
        response = self.client.post(
            reverse("delivery_toggle"),
            {"available": "true"},
        )
        self.assertRedirects(response, reverse("account_documents"))
        response = self.client.post(
            reverse("delivery_accept", kwargs={"task_id": 999999}),
        )
        self.assertRedirects(response, reverse("account_documents"))
