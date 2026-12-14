from django.conf import settings
from django.utils.translation import gettext_lazy as _

from .forms import ROLE_DOCUMENT_KINDS
from .models import User
from .permissions import EARNING_ROLES, MARKETPLACE_BUYER_ROLES, has_role_access
from .seo import INDEXABLE_URL_NAMES, SEO_DESCRIPTIONS


ROLE_NAVIGATION = (
    ("marketplace", _("Marketplace"), MARKETPLACE_BUYER_ROLES),
    ("tractor_board", _("Tractors"), {User.Role.FARMER, User.Role.TRACTOR_DEALER}),
    ("equipment_board", _("Equipment"), {User.Role.FARMER, User.Role.EQUIPMENT_DEALER}),
    ("job_board", _("Farm jobs"), {User.Role.FARMER, User.Role.WORKER}),
    ("vehicle_board", _("Vehicles"), {User.Role.FARMER, User.Role.VEHICLE}),
    ("driver_board", _("Drivers"), {User.Role.FARMER, User.Role.VEHICLE}),
    ("lab_board", _("Labs"), {User.Role.FARMER, User.Role.LAB_OWNER}),
    ("bulk_board", _("Bulk requirements"), {User.Role.FARMER, User.Role.COMPANY}),
)


def _permitted_navigation(user):
    if not user.is_authenticated or user.account_status != User.AccountStatus.APPROVED:
        return []
    return [
        {"url_name": url_name, "label": label}
        for url_name, label, roles in ROLE_NAVIGATION
        if any(has_role_access(user, role) for role in roles)
    ]


def _account_navigation(user):
    if not user.is_authenticated or user.account_status != User.AccountStatus.APPROVED:
        return []
    items = [
        {"url_name": "account_profile", "label": _("Profile")},
    ]
    if ROLE_DOCUMENT_KINDS.get(user.role):
        items.append({"url_name": "account_documents", "label": _("Documents")})
    if user.role in EARNING_ROLES:
        items.append({"url_name": "account_payout", "label": _("Payout details")})
    items.extend(
        [
            {"url_name": "account_payments", "label": _("Payments and earnings")},
            {"url_name": "account_security", "label": _("Security")},
        ]
    )
    return items


def notifications(request):
    unread_count = 0
    if request.user.is_authenticated:
        unread_count = request.user.notifications.filter(read_at__isnull=True).count()
    return {
        "unread_notifications": unread_count,
        "permitted_navigation": _permitted_navigation(request.user),
        "account_navigation": _account_navigation(request.user),
    }


def seo_metadata(request):
    route_name = getattr(request.resolver_match, "url_name", None)
    is_indexable = not request.user.is_authenticated and route_name in INDEXABLE_URL_NAMES
    return {
        "seo_robots": "index,follow" if is_indexable else "noindex,nofollow",
        "seo_canonical_url": f"{settings.SITE_URL}{request.path}" if is_indexable else "",
        "seo_description": SEO_DESCRIPTIONS.get(route_name, ""),
    }
