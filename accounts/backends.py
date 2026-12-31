from django.contrib.auth import get_user_model
from django.contrib.auth.backends import ModelBackend

from employees.phone import normalize_phone


def find_user(identifier):
    """The employee whose email or phone number matches, or None."""
    identifier = (identifier or "").strip()
    if not identifier:
        return None
    User = get_user_model()
    if "@" in identifier:
        return User.objects.filter(email__iexact=identifier).first()
    phone = normalize_phone(identifier)
    return User.objects.filter(phone=phone).first() if phone else None


class EmailOrPhoneBackend(ModelBackend):
    """Sign in with an email address or phone number and a password.

    Permissions come from ModelBackend: the employee's roles plus any direct
    permissions; superusers have all of them. Inactive employees cannot sign in
    and are signed out on their next request.
    """

    def authenticate(self, request, username=None, password=None, **kwargs):
        user = find_user(username or kwargs.get(get_user_model().USERNAME_FIELD))
        if user is None:
            get_user_model()().set_password(password)  # same time cost as a real check
            return None
        if user.check_password(password) and self.user_can_authenticate(user):
            return user
        return None
