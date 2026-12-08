from django.contrib.auth import get_user_model
from django.contrib.auth.backends import BaseBackend


class EmailBackend(BaseBackend):
    """Local password authentication by email. Inactive users never authenticate and `get_user` returns None for them,
    so deactivating a user also ends every session they hold, on its next request."""

    def authenticate(self, request, email=None, password=None, **kwargs):
        if not email or not password:
            return None
        User = get_user_model()
        user = User.objects.filter(email=email.strip().lower()).first()
        if user is None:
            User().set_password(password)  # equalise timing with a real check (no account-existence oracle)
            return None
        if user.check_password(password) and user.is_active:
            return user
        return None

    def get_user(self, user_id):
        user = get_user_model().objects.filter(pk=user_id).first()
        return user if user is not None and user.is_active else None
