from django.utils.translation import gettext_lazy as _

from .models import User
from .permissions import MARKETPLACE_BUYER_ROLES, has_role_access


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


def notifications(request):
    unread_count = 0
    if request.user.is_authenticated:
        unread_count = request.user.notifications.filter(read_at__isnull=True).count()
    return {
        "unread_notifications": unread_count,
        "permitted_navigation": _permitted_navigation(request.user),
    }
