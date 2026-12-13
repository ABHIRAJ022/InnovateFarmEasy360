from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend


class EmailBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, email=None, **kwargs):
        identifier = (email or username or "").strip().lower()
        if not identifier or not password:
            return None
        try:
            user = get_user_model().objects.get(email__iexact=identifier)
        except get_user_model().DoesNotExist:
            get_user_model()().set_password(password)
            return None
        return (
            user
            if user.check_password(password)
            and user.is_active
            and user.account_status == user.AccountStatus.APPROVED
            else None
        )

    def get_user(self, user_id):
        try:
            return get_user_model().objects.get(pk=user_id)
        except get_user_model().DoesNotExist:
            return None
