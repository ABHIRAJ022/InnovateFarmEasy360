from django.contrib.auth import logout
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.utils.translation import gettext as _

from .models import User


class PendingAccountAccessMiddleware:
    allowed_prefixes = (
        "/dashboard/",
        "/profile/",
        "/verification/documents/",
        "/uploads/cloudinary/document-signature/",
        "/uploads/cloudinary/profile-signature/",
        "/register/",
        "/login/",
        "/verify/",
        "/verify-otp/",
        "/logout/",
        "/complaints/new/",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if (
            user.is_authenticated
            and user.role == User.Role.ADMIN
            and request.path.startswith("/admin/")
            and not request.session.get("admin_otp_verified")
        ):
            logout(request)
            return redirect("login")
        if (
            user.is_authenticated
            and user.account_status != User.AccountStatus.APPROVED
            and not request.path.startswith(self.allowed_prefixes)
        ):
            raise PermissionDenied(_("Your account is limited to profile and document actions until approved."))
        return self.get_response(request)


class NoCacheAuthenticatedMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        authenticated = request.user.is_authenticated
        response = self.get_response(request)
        if authenticated:
            response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response["Pragma"] = "no-cache"
            response["Expires"] = "0"
        return response
