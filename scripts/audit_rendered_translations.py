from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import secrets
import sys
from collections import defaultdict
from datetime import timedelta
from gettext import translation
from html.parser import HTMLParser
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE_DIR))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

SOURCE_CONTENTS: dict[Path, str] = {}


class VisibleContentParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.content: list[tuple[str, str]] = []
        self._ignored_tags: list[str] = []

    def handle_starttag(self, tag: str, attributes: list[tuple[str, str | None]]) -> None:
        attrs = dict(attributes)
        if tag in {"script", "style", "noscript", "template"}:
            self._ignored_tags.append(tag)
        if self._ignored_tags:
            return
        for name in ("placeholder", "title", "aria-label", "alt"):
            value = attrs.get(name)
            if value:
                self.content.append((name, value))
        if tag == "input" and attrs.get("type", "").lower() in {"button", "submit", "reset"}:
            value = attrs.get("value")
            if value:
                self.content.append(("button value", value))

    def handle_endtag(self, tag: str) -> None:
        if self._ignored_tags and self._ignored_tags[-1] == tag:
            self._ignored_tags.pop()

    def handle_data(self, data: str) -> None:
        text = " ".join(data.split())
        if text and not self._ignored_tags:
            self.content.append(("text", text))


def parse_po(path: Path) -> dict[str, dict[str, object]]:
    entries: dict[str, dict[str, object]] = {}
    for block in path.read_text(encoding="utf-8").split("\n\n"):
        if not block.strip():
            continue
        entry: dict[str, object] = {"msgid": "", "msgstr": "", "refs": [], "fuzzy": False}
        current = ""
        for line in block.splitlines():
            if line.startswith("#:"):
                entry["refs"] = list(entry["refs"]) + line[2:].strip().split()
            elif line.startswith("#,") and "fuzzy" in {flag.strip() for flag in line.split(",")}:
                entry["fuzzy"] = True
            elif line.startswith("msgid "):
                current = "msgid"
                entry[current] = ast.literal_eval(line[6:])
            elif line.startswith("msgstr "):
                current = "msgstr"
                entry[current] = ast.literal_eval(line[7:])
            elif line.startswith('"') and current in {"msgid", "msgstr"}:
                entry[current] = str(entry[current]) + ast.literal_eval(line)
            elif line.startswith("msgid_plural"):
                current = ""
            elif line.startswith("msgstr["):
                current = ""
        msgid = str(entry["msgid"])
        if msgid:
            entries[msgid] = entry
    return entries


def normalize_source_path(reference: str) -> str:
    return reference.rsplit(":", 1)[0].replace("\\", "/")


def catalog_entry_for(text: str, catalog: dict[str, dict[str, object]]) -> tuple[str | None, dict[str, object] | None]:
    if text in catalog:
        return text, catalog[text]
    matches = [
        (source, entry)
        for source, entry in catalog.items()
        if source and source in text
    ]
    if matches:
        return max(matches, key=lambda match: len(match[0]))
    for source, entry in catalog.items():
        if "%(" not in source:
            continue
        pattern = re.sub(r"%\([^)]+\)s", r".+?", re.escape(source))
        if re.search(pattern, text):
            return source, entry
    return None, None


def source_for(
    text: str,
    templates: list[str],
    entry: dict[str, object] | None,
) -> str:
    if entry:
        refs = entry["refs"]
        if refs:
            template_refs = [
                normalize_source_path(str(reference))
                for reference in refs
                if normalize_source_path(str(reference)) in templates
            ]
            return template_refs[0] if template_refs else normalize_source_path(str(refs[0]))
    for template in templates:
        path = BASE_DIR / template
        if path.is_file() and text in source_text(path):
            return template
    for relative in source_file_paths():
        if text in source_text(relative):
            return relative.relative_to(BASE_DIR).as_posix()
    return templates[0] if templates else "not found in source files"


def source_file_paths() -> list[Path]:
    return [
        *BASE_DIR.glob("market/*.py"),
        *BASE_DIR.glob("templates/**/*.html"),
        *BASE_DIR.glob("static/market/*.js"),
    ]


def source_text(path: Path) -> str:
    if path not in SOURCE_CONTENTS:
        try:
            SOURCE_CONTENTS[path] = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            SOURCE_CONTENTS[path] = ""
    return SOURCE_CONTENTS[path]


def is_english(text: str, language: str) -> bool:
    text = text.strip()
    if not text or text.isdecimal():
        return False
    text = text.replace("InnovateFarmEasy360", "")
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "", text)
    preserved_terms = {
        "API", "CLOUDINARY", "CSRF", "DJANGO", "GSTIN", "HP", "HTML",
        "ID", "IFSC", "JPEG", "JPG", "JSON", "KG", "MB", "MP4", "PDF",
        "PIN", "PNG", "PUC", "RAZORPAY", "RC", "SMS", "OTP", "UPI", "URL",
        "WEBM", "WEBP",
    }
    words = re.findall(r"[A-Za-z]{2,}", text)
    untranslated = [
        word for word in words
        if word.upper() not in preserved_terms
    ]
    return bool(untranslated)


def translation_reason(
    text: str,
    language: str,
    entry: dict[str, object] | None,
    catalog_source: str | None,
    compiled_gettext,
    source: str,
    seeded_user_text: set[str],
) -> str:
    if text in seeded_user_text:
        return "user-entered/database content; intentionally left unchanged"
    if not entry:
        if source.startswith("templates/"):
            return "template text is not marked for translation"
        if source.endswith(".js"):
            return "hardcoded JavaScript text"
        if source.endswith(".py"):
            return "hardcoded Python text or unextracted gettext"
        return "dynamic content; inspect rendered source"
    if entry["fuzzy"]:
        return "fuzzy msgstr"
    if not entry["msgstr"]:
        return "missing msgstr"
    source_text = catalog_source or text
    if compiled_gettext(source_text) == source_text:
        if source.endswith(".py"):
            return "Python string is rendered in English; check eager gettext/lazy translation"
        return ".mo missing, stale, or not being used"
    if compiled_gettext(source_text) != source_text:
        return "rendered English text bypasses the compiled gettext translation"
    return f"unclassified ({language})"


def remove_seeded_content(text: str, seeded_user_text: set[str]) -> str:
    remaining = text
    for value in sorted(seeded_user_text, key=len, reverse=True):
        if value:
            remaining = remaining.replace(value, "")
    return " ".join(re.sub(r"[\s.,·:—-]+", " ", remaining).split())


def create_audit_users():
    from django.utils import timezone

    from market.models import (
        AreaAdminAssignment,
        DriverProfile,
        LabProfile,
        ServiceArea,
        User,
    )

    seeded_user_text: set[str] = set()
    users = {}
    password = "AuditOnly-Strong-Password-123!"
    for role, _label in User.Role.choices:
        if role == User.Role.ADMIN:
            user = User.objects.create_superuser(
                email="audit-admin@example.test",
                password=password,
                first_name="Audit",
                last_name="Admin",
                district="Ahmedabad",
                pincode="380001",
            )
        elif role == User.Role.AREA_ADMIN:
            user = User(
                email="audit-area-admin@example.test",
                role=role,
                first_name="Audit",
                last_name="AreaAdmin",
                district="Ahmedabad",
                pincode="380001",
                is_active=True,
                email_verified=True,
                account_status=User.AccountStatus.APPROVED,
            )
            user.set_password(password)
            user.save()
            area = ServiceArea.objects.create(district="Ahmedabad", pincode="380001")
            AreaAdminAssignment.objects.create(
                administrator=user,
                area=area,
                permissions=["users", "documents", "listings", "professionals", "complaints", "orders", "videos"],
            )
        else:
            user = User.objects.create_user(
                email=f"audit-{role}@example.test",
                password=password,
                role=role,
                first_name="Audit",
                last_name=role.title(),
                district="Ahmedabad",
                pincode="380001",
                service_area="Ahmedabad",
                is_active=True,
                email_verified=True,
                account_status=User.AccountStatus.APPROVED,
            )
            if role == User.Role.PHARMA:
                user.licence_number = "AUDIT-PHARMA-LICENCE"
                user.licence_expiry = timezone.localdate() + timedelta(days=365)
                user.licence_verified = True
            elif role == User.Role.COMPANY:
                user.business_name = "Audit Farm Company"
                user.authorised_person = "Audit Company Manager"
                user.company_logo_url = "https://res.cloudinary.com/audit/image/upload/company.png"
            elif role == User.Role.SHOPKEEPER:
                user.business_name = "Audit Farm Shop"
            elif role == User.Role.TRACTOR_DEALER:
                user.business_name = "Audit Tractor Dealer"
                user.authorised_person = "Audit Tractor Manager"
                user.dealer_brands = "Audit Brand"
                user.company_logo_url = "https://res.cloudinary.com/audit/image/upload/tractor-dealer.png"
            elif role == User.Role.EQUIPMENT_DEALER:
                user.business_name = "Audit Equipment Dealer"
                user.authorised_person = "Audit Equipment Manager"
                user.dealer_categories = "Trolley"
                user.company_logo_url = "https://res.cloudinary.com/audit/image/upload/equipment-dealer.png"
            if role in {
                User.Role.PHARMA,
                User.Role.COMPANY,
                User.Role.SHOPKEEPER,
                User.Role.TRACTOR_DEALER,
                User.Role.EQUIPMENT_DEALER,
            }:
                user.save()
        seeded_user_text.update(
            {
                user.email,
                user.first_name,
                user.last_name,
                user.get_full_name(),
                user.district,
                user.pincode,
                user.service_area,
            }
        )
        users[role] = user

    driver = users[User.Role.DRIVER]
    DriverProfile.objects.create(
        user=driver,
        licence_number="AUDIT-DL",
        licence_type="LMV",
        licence_expiry=timezone.localdate() + timedelta(days=365),
        licence_document_id="private/audit-driver.pdf",
        licence_document_format="pdf",
        experience_years=1,
        service_districts="Ahmedabad",
        approved=True,
    )
    lab_user = users[User.Role.LAB_OWNER]
    LabProfile.objects.create(
        user=lab_user,
        lab_name="Audit Lab",
        registration_number="AUDIT-LAB",
        address="Ahmedabad",
        service_areas="Ahmedabad",
        registration_document_id="private/audit-lab.pdf",
        registration_document_format="pdf",
        approved=True,
    )
    seeded_user_text.update({
        "Audit Lab",
        "AUDIT-LAB",
        "Audit Farm Company",
        "Audit Company Manager",
        "Audit Farm Shop",
        "Audit Tractor Dealer",
        "Audit Tractor Manager",
        "AUDIT-DL",
        "LMV",
        "Audit Equipment Dealer",
        "Audit Equipment Manager",
        "Audit Brand",
        "Trolley",
        "audit-code@example.test",
        "audit-reset@example.test",
        "audit-invite@example.test",
    })
    return users, seeded_user_text


def run_audit(output_path: Path | None, baseline: dict[str, object] | None = None) -> int:
    import django

    django.setup()

    from django.conf import settings
    from django.test import Client
    from django.test import override_settings
    from django.test.utils import setup_test_environment, teardown_test_environment
    from django.test.runner import DiscoverRunner
    from django.urls import path, reverse
    from django.utils import timezone
    from types import ModuleType, SimpleNamespace
    from unittest.mock import patch
    from market import views
    from market.models import (
        AdminInvitation,
        EquipmentListing,
        EquipmentOrder,
        LabBooking,
        LabPayment,
        LabProfile,
        LabTest,
        Listing,
        Order,
        Payment,
        ServiceArea,
        TractorEnquiry,
        TractorListing,
        User,
    )

    runner = DiscoverRunner(verbosity=0)
    setup_test_environment()
    database_config = runner.setup_databases()
    try:
        users, seeded_user_text = create_audit_users()
        public_routes = (
            "home", "about", "privacy", "terms", "refunds", "contact",
            "register_roles", "login", "forgot_password", "marketplace",
            "tractor_board", "equipment_board", "job_board", "vehicle_board",
            "driver_board", "lab_board", "bulk_board",
        )
        all_public = [(name, reverse(name)) for name in public_routes]
        registration_routes = [
            (f"register:{role}", reverse("register", kwargs={"role": role}))
            for role, _label in User.Role.choices
            if role not in {User.Role.ADMIN, User.Role.AREA_ADMIN}
        ]
        public_forms = [
            ("register:farmer-invalid", reverse("register", kwargs={"role": User.Role.FARMER}), "POST", {}),
            ("login-invalid", reverse("login"), "POST", {}),
            ("forgot-password-invalid", reverse("forgot_password"), "POST", {"email": "not-an-email"}),
            ("contact-invalid", reverse("contact"), "POST", {}),
        ]
        audit_500_urlconf = ModuleType("translation_audit_urlconf")
        audit_500_urlconf.urlpatterns = [path("audit-500/", views.server_error)]
        language_catalogs = {
            language: parse_po(BASE_DIR / "locale" / language / "LC_MESSAGES" / "django.po")
            for language in ("hi", "gu")
        }
        compiled_catalogs = {
            language: translation(
                "django",
                localedir=BASE_DIR / "locale",
                languages=[language],
                fallback=True,
            )
            for language in ("hi", "gu")
        }
        rendered = []
        errors = []

        def capture(client, language, persona, page, url, method="GET", data=None):
            client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            response = (
                client.post(
                    url,
                    data or {},
                    follow=True,
                    secure=True,
                    HTTP_ACCEPT_LANGUAGE=language,
                )
                if method == "POST"
                else client.get(url, follow=True, secure=True, HTTP_ACCEPT_LANGUAGE=language)
            )
            templates = [
                template.origin.name.removeprefix(str(BASE_DIR) + "/")
                for template in getattr(response, "templates", ())
                if getattr(template, "origin", None)
            ]
            expected_templates = {
                "verify-otp": "templates/market/verify_otp.html",
                "verify-otp-errors": "templates/market/verify_otp.html",
                "verify-otp-alias": "templates/market/verify_otp.html",
                "reset-password": "templates/market/reset_password.html",
                "reset-password-errors": "templates/market/reset_password.html",
            }
            expected_template = expected_templates.get(page)
            if expected_template and expected_template not in templates:
                errors.append(
                    f"{language}/{persona}/{page}: expected {expected_template}, rendered {templates}"
                )
            parser = VisibleContentParser()
            parser.feed(response.content.decode(response.charset or "utf-8", errors="replace"))
            catalog = language_catalogs[language]
            compiled = compiled_catalogs[language]
            items = []
            seen = set()
            for kind, text in parser.content:
                key = (kind, text)
                remaining = remove_seeded_content(text, seeded_user_text)
                if key in seen or not is_english(remaining, language):
                    continue
                seen.add(key)
                catalog_source, entry = catalog_entry_for(text, catalog)
                source = source_for(text, templates, entry)
                reason = translation_reason(
                    text,
                    language,
                    entry,
                    catalog_source,
                    compiled.gettext,
                    source,
                    seeded_user_text,
                )
                item = {
                    "language": language,
                    "persona": persona,
                    "page": page,
                    "url": url,
                    "field": kind,
                    "text": text,
                    "source": source,
                    "reason": reason,
                    "catalog_source": catalog_source,
                    "status": response.status_code,
                }
                items.append(item)
            rendered.append(
                {
                    "language": language,
                    "persona": persona,
                    "page": page,
                    "url": url,
                    "template": templates,
                    "status": response.status_code,
                    "english_count": len(items),
                    "findings": items,
                }
            )
            if response.status_code >= 500 and page != "server-error":
                errors.append(f"{language}/{persona}/{page}: HTTP {response.status_code}")

        for language in ("hi", "gu"):
            visitor = Client()
            visitor.raise_request_exception = False
            for name, url in all_public:
                capture(visitor, language, "visitor", name, url)
            for name, url in registration_routes:
                capture(visitor, language, "visitor", name, url)
                capture(visitor, language, "visitor", name + "-errors", url, "POST", {})
            for name, url, method, data in public_forms:
                capture(visitor, language, "visitor", name, url, method, data)
            session = visitor.session
            session["pending_verify_email"] = "audit-code@example.test"
            session.save()
            visitor.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
            capture(visitor, language, "visitor", "verify-otp", reverse("verify_otp"))
            capture(
                visitor,
                language,
                "visitor",
                "verify-otp-errors",
                reverse("verify_otp"),
                "POST",
                {"code": "invalid"},
            )
            capture(visitor, language, "visitor", "verify-otp-alias", reverse("verify_otp_alias"))
            session = visitor.session
            session["reset_email"] = "audit-reset@example.test"
            session.save()
            visitor.cookies[settings.SESSION_COOKIE_NAME] = session.session_key
            capture(visitor, language, "visitor", "reset-password", reverse("reset_password"))
            capture(
                visitor,
                language,
                "visitor",
                "reset-password-errors",
                reverse("reset_password"),
                "POST",
                {},
            )
            with override_settings(DEBUG=False):
                capture(visitor, language, "visitor", "not-found", "/translation-audit-missing/")
            with override_settings(ROOT_URLCONF=audit_500_urlconf):
                capture(visitor, language, "visitor", "server-error", "/audit-500/")

            for role, user in users.items():
                client = Client()
                client.raise_request_exception = False
                client.force_login(user)
                persona = str(role)
                for name, url in all_public:
                    capture(client, language, persona, name, url)
                capture(
                    client,
                    language,
                    persona,
                    "register-role-signed-in",
                    reverse("register", kwargs={"role": role}),
                )
                capture(client, language, persona, "verify-otp-signed-in", reverse("verify_otp"))
                capture(client, language, persona, "verify-otp-alias-signed-in", reverse("verify_otp_alias"))
                for name, url in (
                    ("dashboard", reverse("dashboard")),
                    ("profile", reverse("account_profile")),
                    ("notifications", reverse("notifications")),
                    ("complaints", reverse("complaint_create")),
                ):
                    capture(client, language, persona, name, url)
                capture(client, language, persona, "profile-errors", reverse("account_profile"), "POST", {})
                if role not in {User.Role.ADMIN, User.Role.AREA_ADMIN}:
                    for page, route_name in (
                        ("account-profile", "account_profile"),
                        ("account-documents", "account_documents"),
                        ("account-payments", "account_payments"),
                        ("account-security", "account_security"),
                    ):
                        capture(client, language, persona, page, reverse(route_name))
                    capture(
                        client,
                        language,
                        persona,
                        "account-documents-errors",
                        reverse("document_submit"),
                        "POST",
                        {},
                    )
                    capture(
                        client,
                        language,
                        persona,
                        "account-profile-errors",
                        reverse("account_profile"),
                        "POST",
                        {},
                    )
                    capture(
                        client,
                        language,
                        persona,
                        "account-security-errors",
                        reverse("account_security"),
                        "POST",
                        {},
                    )
                    capture(
                        client,
                        language,
                        persona,
                        "account-payout",
                        reverse("account_payout"),
                    )
                with override_settings(DEBUG=False):
                    capture(client, language, persona, "not-found", "/translation-audit-missing/")
                with override_settings(ROOT_URLCONF=audit_500_urlconf):
                    capture(client, language, persona, "server-error", "/audit-500/")
                if role == User.Role.AREA_ADMIN:
                    capture(client, language, persona, "area-admin", reverse("area_admin_dashboard"))
                elif role == User.Role.ADMIN:
                    capture(client, language, persona, "super-admin", reverse("super_admin_dashboard"))
                else:
                    capture(
                        client,
                        language,
                        persona,
                        "role-dashboard",
                        reverse("role_dashboard", kwargs={"role": role}),
                    )

                form_paths = {
                    User.Role.FARMER: (("job-create-errors", "job_create"),),
                    User.Role.SHOPKEEPER: (("listing-create-errors", "listing_create"),),
                    User.Role.PHARMA: (("listing-create-errors", "listing_create"),),
                    User.Role.COMPANY: (
                        ("listing-create-errors", "listing_create"),
                        ("bulk-create-errors", "bulk_create"),
                    ),
                    User.Role.VEHICLE: (("vehicle-create-errors", "vehicle_create"),),
                    User.Role.LAB_OWNER: (("lab-test-create-errors", "lab_test_create"),),
                    User.Role.TRACTOR_DEALER: (("tractor-listing-errors", "tractor_listing_create"),),
                    User.Role.EQUIPMENT_DEALER: (("equipment-listing-errors", "equipment_listing_create"),),
                }.get(role, ())
                for page, route_name in form_paths:
                    path = reverse(route_name)
                    capture(client, language, persona, page, path, "GET")
                    capture(client, language, persona, page, path, "POST", {})
                capture(client, language, persona, "complaint-form-errors", reverse("complaint_create"), "POST", {})

        farmer = users[User.Role.FARMER]
        company = users[User.Role.COMPANY]
        listing = Listing.objects.create(
            seller=farmer,
            title="Audit Produce",
            description="Audit-only sample listing",
            category=Listing.Category.CROPS,
            price="25.00",
            quantity="12.000",
            unit="kg",
            district="Ahmedabad",
            active=True,
            status=Listing.Status.APPROVED,
        )
        tractor_listing = TractorListing.objects.create(
            dealer=users[User.Role.TRACTOR_DEALER],
            brand="Audit Brand",
            model_name="Audit Tractor Model",
            horsepower=45,
            year=2025,
            condition=TractorListing.Condition.NEW,
            price="600000.00",
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        tractor_enquiry = TractorEnquiry.objects.create(
            listing=tractor_listing,
            farmer=farmer,
            request_type=TractorEnquiry.RequestType.ENQUIRY,
            status=TractorEnquiry.Status.BOOKED,
            quoted_price="600000.00",
            booking_deposit="10000.00",
        )
        equipment_listing = EquipmentListing.objects.create(
            dealer=users[User.Role.EQUIPMENT_DEALER],
            category=EquipmentListing.Category.TROLLEY,
            brand="Audit Brand",
            model_name="Audit Equipment Model",
            specifications="Audit-only specifications",
            listing_type=EquipmentListing.ListingType.SALE,
            price="30000.00",
            stock=2,
            district="Ahmedabad",
            status=Listing.Status.APPROVED,
            active=True,
        )
        equipment_order = EquipmentOrder.objects.create(
            listing=equipment_listing,
            buyer=farmer,
            quantity=1,
            unit_price="30000.00",
            total="30000.00",
            status=EquipmentOrder.Status.ACCEPTED,
        )
        lab_profile = LabProfile.objects.get(user=users[User.Role.LAB_OWNER])
        lab_profile.approved = True
        lab_profile.save(update_fields=["approved"])
        lab_test = LabTest.objects.create(
            lab=lab_profile,
            name="Audit Soil Test",
            category=LabTest.Category.SOIL,
            description="Audit-only test description",
            price="500.00",
            status=Listing.Status.APPROVED,
            active=True,
        )
        invite_token = secrets.token_urlsafe(32)
        invitation = AdminInvitation.objects.create(
            email="audit-invite@example.test",
            token_hash=hashlib.sha256(invite_token.encode()).hexdigest(),
            invited_by=users[User.Role.ADMIN],
            expires_at=timezone.now() + timedelta(days=1),
        )
        invitation.areas.add(ServiceArea.objects.get(district="Ahmedabad", pincode="380001"))
        seeded_user_text.update({
            "Audit Produce",
            "Audit-only sample listing",
            "Audit Brand",
            "Audit Tractor Model",
            "Audit Equipment Model",
            "Audit-only specifications",
            "Audit Soil Test",
            "Audit-only test description",
        })
        for language in ("hi", "gu"):
            visitor = Client()
            visitor.raise_request_exception = False
            capture(
                visitor,
                language,
                "visitor",
                "area-admin-invitation",
                reverse("area_admin_invite_accept", kwargs={"token": invite_token}),
            )
            farmer_client = Client()
            farmer_client.raise_request_exception = False
            farmer_client.force_login(farmer)
            company_client = Client()
            company_client.raise_request_exception = False
            company_client.force_login(company)
            with override_settings(
                RAZORPAY_KEY_ID="rzp_test_translation_audit",
                RAZORPAY_KEY_SECRET="translation-audit-secret",
            ), patch(
                "market.views.create_razorpay_order",
                side_effect=lambda order: Payment.objects.create(
                    order=order,
                    gateway_order_id=f"AUDIT-PAY-{order.pk}",
                    amount=order.total,
                ),
            ):
                capture(
                    company_client,
                    language,
                    str(User.Role.COMPANY),
                    "payment-checkout",
                    reverse("order_create", kwargs={"listing_id": listing.pk}),
                    "POST",
                    {"quantity": "1", "payment_method": Order.PaymentMethod.RAZORPAY},
                )
            order = Order.objects.filter(listing=listing, buyer=company).latest("pk")
            order.status = Order.Status.ACCEPTED
            order.save(update_fields=["status"])
            capture(
                farmer_client,
                language,
                str(User.Role.FARMER),
                "order-invoice",
                reverse("order_invoice", kwargs={"order_id": order.pk}),
            )
            capture(
                company_client,
                language,
                str(User.Role.COMPANY),
                "order-invoice",
                reverse("order_invoice", kwargs={"order_id": order.pk}),
            )
            for role, record in (
                (User.Role.TRACTOR_DEALER, tractor_enquiry),
                (User.Role.EQUIPMENT_DEALER, equipment_order),
            ):
                dealer_client = Client()
                dealer_client.raise_request_exception = False
                dealer_client.force_login(users[role])
                kind = "tractor" if role == User.Role.TRACTOR_DEALER else "equipment"
                capture(
                    dealer_client,
                    language,
                    str(role),
                    f"{kind}-invoice",
                    reverse("dealer_invoice", kwargs={"kind": kind, "object_id": record.pk}),
                )
                capture(
                    farmer_client,
                    language,
                    str(User.Role.FARMER),
                    f"{kind}-invoice",
                    reverse("dealer_invoice", kwargs={"kind": kind, "object_id": record.pk}),
                )
            lab_client = Client()
            lab_client.raise_request_exception = False
            lab_client.force_login(farmer)
            with override_settings(
                RAZORPAY_KEY_ID="rzp_test_translation_audit",
                RAZORPAY_KEY_SECRET="translation-audit-secret",
            ), patch(
                "market.views.create_lab_razorpay_order",
                side_effect=lambda booking: LabPayment.objects.create(
                    booking=booking,
                    gateway_order_id=f"AUDIT-LAB-PAY-{booking.pk}",
                    amount=booking.amount,
                ),
            ):
                capture(
                    lab_client,
                    language,
                    str(User.Role.FARMER),
                    "lab-payment-checkout",
                    reverse("lab_booking_create", kwargs={"test_id": lab_test.pk}),
                    "POST",
                    {
                        "sample_description": "Audit sample",
                        "payment_method": LabBooking.PaymentMethod.RAZORPAY,
                    },
                )
            capture(visitor, language, "visitor", "marketplace-with-listings", reverse("marketplace"))
            capture(visitor, language, "visitor", "tractor-board-with-listings", reverse("tractor_board"))
            capture(visitor, language, "visitor", "equipment-board-with-listings", reverse("equipment_board"))

        summary = defaultdict(int)
        findings = []
        for page in rendered:
            summary[(page["language"], page["persona"], page["page"])] += page["english_count"]
            findings.extend(page["findings"])
        report = {
            "rendered_pages": rendered,
            "findings": findings,
            "summary": [
                {"language": language, "persona": persona, "page": page, "english_count": count}
                for (language, persona, page), count in sorted(summary.items())
            ],
            "errors": errors,
            "total_english_findings": len(findings),
        }
        if output_path:
            output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Rendered responses: {len(rendered)}; remaining English items: {len(findings)}")
        baseline_counts = {}
        if baseline:
            baseline_counts = {
                (row["language"], row["persona"], row["page"]): row["english_count"]
                for row in baseline["summary"]
            }
            print("English findings per language/persona/page (before → after):")
        else:
            print("English findings per language/persona/page:")
        for row in report["summary"]:
            key = (row["language"], row["persona"], row["page"])
            if baseline:
                before = baseline_counts.get(key, 0)
                print(
                    f"{row['language']:>2} {row['persona']:<18} {row['page']:<30} "
                    f"{before:>3} → {row['english_count']:>3}"
                )
            else:
                print(
                    f"{row['language']:>2} {row['persona']:<18} {row['page']:<30} "
                    f"{row['english_count']:>3}"
                )
        if baseline:
            for key, before in sorted(baseline_counts.items()):
                if key not in summary:
                    language, persona, page = key
                    print(f"{language:>2} {persona:<18} {page:<30} {before:>3} →   0")
        if output_path:
            print(f"Detailed findings: {output_path}")
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return int(bool(errors or findings))
    finally:
        runner.teardown_databases(database_config)
        teardown_test_environment()


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit rendered Hindi and Gujarati page content.")
    parser.add_argument("--output", type=Path, help="Write all page-level findings as JSON.")
    parser.add_argument("--baseline", type=Path, help="Compare page counts with an earlier JSON report.")
    args = parser.parse_args()
    if args.baseline:
        import json

        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
    else:
        baseline = None
    return run_audit(args.output, baseline)


if __name__ == "__main__":
    raise SystemExit(main())
