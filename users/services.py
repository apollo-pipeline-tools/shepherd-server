import hashlib
import secrets
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework_simplejwt.tokens import RefreshToken

from users.models import User, HandoffCode, JWTToken

# How long a used code is kept before housekeeping may delete it.
USED_CODE_RETENTION = timedelta(hours=24)


class InvalidHandoffCode(Exception):
    """Unknown, used or expired code, or inactive or client user. Not told apart."""


def record_session(user, refresh, *, os="", browser="", ip=None):
    """Track an issued refresh token so it can be revoked on its own."""
    expires = RefreshToken(str(refresh))["exp"]
    return JWTToken.objects.create(
        user=user,
        refresh_token=str(refresh),
        os=os[:50],
        browser=browser[:150],
        ip=ip,
        expires_time=timezone.datetime.fromtimestamp(
            expires, tz=timezone.get_current_timezone()
        ),
    )


def _hash_code(code):
    return hashlib.sha256(code.encode()).hexdigest()


def create_handoff_code(user, client):
    """Return (raw_code, HandoffCode). The raw code is not stored anywhere."""
    now = timezone.now()
    HandoffCode.objects.filter(
        Q(expires_at__lte=now) | Q(used_at__lt=now - USED_CODE_RETENTION),
        user=user,
    ).delete()
    code = secrets.token_urlsafe(32)
    record = HandoffCode.objects.create(
        user=user,
        client=client,
        code_hash=_hash_code(code),
        expires_at=now + timedelta(seconds=settings.HANDOFF_CODE_TTL),
    )
    return code, record


@transaction.atomic
def exchange_handoff_code(code, *, os="", ip=None):
    """Spend a code and return a new, separately revocable token pair."""
    record = (
        HandoffCode.objects.select_for_update(of=("self",))
        .select_related("user")
        .filter(code_hash=_hash_code(code))
        .first()
    )
    if (
        record is None
        or record.used_at is not None
        or record.expires_at <= timezone.now()
        or not record.user.is_active
        or record.user.is_client
    ):
        raise InvalidHandoffCode

    record.used_at = timezone.now()
    record.save(update_fields=["used_at"])

    refresh = RefreshToken.for_user(record.user)
    refresh["client"] = record.client  # copied into the access token too
    record_session(record.user, refresh, os=os, browser=record.client, ip=ip)
    return {"access": str(refresh.access_token), "refresh": str(refresh)}


def revoke_all_sessions(user):
    """
    Log the user out on every device: revoke every active JWTToken. Does not
    deactivate the account (that is User.deactivate()). Used by deactivate()
    and set_password(). Unused handoff codes go too, or one could start a new
    session afterwards. Codes first: the delete waits for an exchange already in
    progress, so the token update below also catches the session it created.
    """
    HandoffCode.objects.filter(user=user, used_at__isnull=True).delete()
    JWTToken.objects.filter(user=user, is_active=True).update(is_active=False)


def create_user_account(*, username, email, password=None, departments=None, **fields):
    user = User.objects.create_user(
        username=username, email=email, password=password, **fields
    )
    if departments:
        user.departments.set(departments)
    return user
