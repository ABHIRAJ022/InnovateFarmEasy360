from django.contrib.auth import logout
from django.shortcuts import redirect

from .models import User


class PendingAccountAccessMiddleware:
    administrator_prefixes = ("/admin/", "/super-admin/", "/area-admin/")

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = request.user
        if (
            user.is_authenticated
            and user.role in {User.Role.ADMIN, User.Role.AREA_ADMIN}
            and request.path.startswith(self.administrator_prefixes)
            and not request.session.get("admin_otp_verified")
        ):
            logout(request)
            return redirect("login")
        if (
            user.is_authenticated
            and user.account_status != User.AccountStatus.APPROVED
        ):
            applicant_id = user.pk
            is_area_admin = user.role == User.Role.AREA_ADMIN
            logout(request)
            if not is_area_admin:
                request.session["account_review_user_id"] = applicant_id
                return redirect("account_status")
            return redirect("login")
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
