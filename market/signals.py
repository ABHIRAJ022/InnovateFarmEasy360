import sys
import traceback

from django.conf import settings
from django.core.signals import got_request_exception
from django.contrib.auth.models import Group, Permission
from django.db.models.signals import post_migrate
from django.dispatch import receiver

from .models import User


@receiver(post_migrate, dispatch_uid="market.create_role_groups")
def create_role_groups(sender, **kwargs):
    if sender.name != "market":
        return
    for role, _label in User.Role.choices:
        group, _created = Group.objects.get_or_create(name=f"role:{role}")
        permission = Permission.objects.filter(codename=f"access_{role}").first()
        if permission and not group.permissions.filter(pk=permission.pk).exists():
            group.permissions.add(permission)
        for user in User.objects.filter(role=role).exclude(groups=group).iterator():
            user.groups.add(group)


@receiver(got_request_exception, dispatch_uid="market.log_development_request_exception")
def log_development_request_exception(sender, request, **kwargs):
    if not (settings.DEBUG or settings.CODESPACES):
        return
    exception_type, exception, traceback_object = sys.exc_info()
    if exception_type is not None and exception is not None:
        traceback.print_exception(
            exception_type,
            exception,
            traceback_object,
            file=sys.stderr,
        )
