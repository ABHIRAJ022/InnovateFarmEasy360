from functools import reduce
from operator import or_

from django.core.exceptions import PermissionDenied
from django.db.models import Q

from .models import AdminAuditLog, AreaAdminAssignment, User


MARKETPLACE_BUYER_ROLES = {
    User.Role.FARMER,
    User.Role.SHOPKEEPER,
    User.Role.PHARMA,
    User.Role.COMPANY,
}
EARNING_ROLES = {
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


def has_role_access(user, role):
    if not user.is_authenticated:
        return False
    if user.is_superuser:
        return True
    return user.role == role and user.has_perm(f"market.access_{role}")


def is_super_admin(user):
    return user.is_authenticated and user.is_superuser and user.role == User.Role.ADMIN


def require_super_admin(user):
    if not is_super_admin(user):
        raise PermissionDenied


def area_admin_scopes(user):
    if not user.is_authenticated or user.role != User.Role.AREA_ADMIN:
        raise PermissionDenied
    return AreaAdminAssignment.objects.filter(administrator=user).select_related("area")


def area_admin_can(user, capability):
    return any(capability in assignment.permissions for assignment in area_admin_scopes(user))


def user_serves_district(user, district):
    if user.role == User.Role.DRIVER:
        profile = getattr(user, "driver_profile", None)
        areas = profile.service_districts if profile else ""
    else:
        areas = user.service_area
    available = {area.strip().casefold() for area in areas.split(",") if area.strip()}
    if not available and user.role == User.Role.WORKER:
        available = {user.district.strip().casefold()} if user.district else set()
    return bool(available and (district or "").strip().casefold() in available)


def area_scope_query(scopes, district_field="district", pincode_field="pincode"):
    area_queries = []
    for assignment in scopes:
        area = assignment.area
        if area.district:
            area_queries.append(Q(**{f"{district_field}__iexact": area.district}))
        if area.pincode:
            area_queries.append(Q(**{f"{pincode_field}__iexact": area.pincode}))
    return reduce(or_, area_queries) if area_queries else Q(pk__in=[])


def object_matches_area(user, district="", pincode=""):
    scopes = area_admin_scopes(user)
    return any(
        (assignment.area.district and assignment.area.district.casefold() == (district or "").strip().casefold())
        or (assignment.area.pincode and assignment.area.pincode == (pincode or "").strip())
        for assignment in scopes
    )


def record_admin_action(actor, action, target, summary, request=None, details=None):
    if not actor.is_authenticated or not (actor.is_staff or actor.role == User.Role.AREA_ADMIN):
        return None
    return AdminAuditLog.objects.create(
        actor=actor,
        action=action,
        target_type=target.__class__.__name__,
        target_id=str(target.pk or ""),
        summary=summary[:500],
        details=details or {},
        ip_address=request.META.get("REMOTE_ADDR") if request else None,
    )
