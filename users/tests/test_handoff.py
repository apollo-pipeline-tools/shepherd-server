import hashlib
from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken

from users.models import HandoffCode, JWTToken
from users.services import create_handoff_code, revoke_all_sessions
from users.tests.factories import ClientRoleFactory, UserFactory

pytestmark = pytest.mark.django_db


def _create(api_client, user, client="maya"):
    api_client.force_authenticate(user=user)
    response = api_client.post(reverse("handoff"), {"client": client})
    api_client.force_authenticate(user=None)
    return response


def _code(api_client, user, client="maya"):
    return _create(api_client, user, client).json()["code"]


def _exchange(api_client, code, **extra):
    return api_client.post(reverse("handoff_exchange"), {"code": code}, **extra)


def test_create_returns_code_with_ttl_and_stores_only_the_hash(api_client, settings):
    settings.HANDOFF_CODE_TTL = 120
    user = UserFactory()
    before = timezone.now()

    response = _create(api_client, user)

    assert response.status_code == 201
    code = response.json()["code"]
    record = HandoffCode.objects.get()
    ttl = timedelta(seconds=120)
    assert before + ttl <= record.expires_at <= timezone.now() + ttl
    assert record.code_hash == hashlib.sha256(code.encode()).hexdigest()
    assert (record.user, record.client, record.used_at) == (user, "maya", None)
    row = HandoffCode.objects.values().get()
    assert all(code not in str(value) for value in row.values())


def test_create_refuses_client_users(api_client):
    user = UserFactory(role=ClientRoleFactory())
    assert _create(api_client, user).status_code == 403
    assert not HandoffCode.objects.exists()


def test_create_requires_authentication(api_client):
    response = api_client.post(reverse("handoff"), {"client": "maya"})
    assert response.status_code == 401


@pytest.mark.parametrize("label", ["", "Maya", "ma ya", "maya.exe", "a" * 33])
def test_create_rejects_bad_client_label(api_client, label):
    assert _create(api_client, UserFactory(), label).status_code == 400
    assert not HandoffCode.objects.exists()


def test_exchange_returns_working_tokens(api_client):
    user = UserFactory()
    code = _code(api_client, user)

    response = _exchange(api_client, code)

    assert response.status_code == 200
    tokens = response.json()
    assert set(tokens) == {"access", "refresh"}
    assert AccessToken(tokens["access"])["client"] == "maya"
    assert RefreshToken(tokens["refresh"])["client"] == "maya"
    assert HandoffCode.objects.get().used_at is not None
    session = JWTToken.objects.get(refresh_token=tokens["refresh"])
    assert (session.user, session.browser, session.is_active) == (user, "maya", True)

    me = api_client.get(
        reverse("user-me"), HTTP_AUTHORIZATION=f"Bearer {tokens['access']}"
    )
    assert me.status_code == 200
    assert me.json()["id"] == str(user.id)
    refreshed = api_client.post(reverse("token_refresh"), {"refresh": tokens["refresh"]})
    assert refreshed.status_code == 200
    assert AccessToken(refreshed.json()["access"])["client"] == "maya"


def test_each_exchange_is_a_separately_revocable_session(api_client):
    user = UserFactory()
    maya = _exchange(api_client, _code(api_client, user, "maya")).json()
    nuke = _exchange(api_client, _code(api_client, user, "nuke")).json()
    assert JWTToken.objects.filter(user=user, is_active=True).count() == 2

    logout = api_client.post(
        reverse("logout"),
        {"refresh": maya["refresh"]},
        HTTP_AUTHORIZATION=f"Bearer {maya['access']}",
    )

    assert logout.status_code == 204
    url = reverse("token_refresh")
    assert api_client.post(url, {"refresh": maya["refresh"]}).status_code == 401
    assert api_client.post(url, {"refresh": nuke["refresh"]}).status_code == 200


def test_code_works_only_once_and_used_matches_unknown(api_client):
    code = _code(api_client, UserFactory())
    assert _exchange(api_client, code).status_code == 200

    used = _exchange(api_client, code)
    unknown = _exchange(api_client, "not-a-code")

    assert used.status_code == unknown.status_code == 400
    assert used.json() == unknown.json()
    assert used.json() == {
        "detail": "Invalid or expired handoff code.",
        "code": "invalid_handoff",
    }
    assert JWTToken.objects.count() == 1


def test_expired_code_is_rejected(api_client):
    code = _code(api_client, UserFactory())
    HandoffCode.objects.update(expires_at=timezone.now() - timedelta(seconds=1))

    response = _exchange(api_client, code)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_handoff"
    assert not JWTToken.objects.exists()


def test_inactive_user_is_rejected(api_client):
    user = UserFactory()
    code = _code(api_client, user)
    user.deactivate()

    response = _exchange(api_client, code)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_handoff"


def test_user_who_became_a_client_is_rejected(api_client):
    user = UserFactory()
    code = _code(api_client, user)
    user.role = ClientRoleFactory()
    user.save(update_fields=["role"])

    response = _exchange(api_client, code)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_handoff"


def test_exchange_ignores_a_garbage_authorization_header(api_client):
    code = _code(api_client, UserFactory())
    response = _exchange(api_client, code, HTTP_AUTHORIZATION="Bearer garbage")
    assert response.status_code == 200


def test_revoking_all_sessions_discards_unused_codes(api_client):
    user, other = UserFactory(), UserFactory()
    code = _code(api_client, user)
    other_code = _code(api_client, other)

    revoke_all_sessions(user)

    assert _exchange(api_client, code).status_code == 400
    assert _exchange(api_client, other_code).status_code == 200


def test_housekeeping_only_removes_this_users_dead_codes():
    user, other = UserFactory(), UserFactory()
    now = timezone.now()
    past, future = now - timedelta(minutes=1), now + timedelta(days=3)

    def make(owner, label, expires_at, used_at=None):
        HandoffCode.objects.create(
            user=owner,
            client=label,
            code_hash=f"{owner.pk}-{label}",
            expires_at=expires_at,
            used_at=used_at,
        )

    make(user, "expired", past)
    make(user, "used-old", future, now - timedelta(hours=25))
    make(user, "used-recent", future, now - timedelta(hours=1))
    make(user, "live", future)
    make(other, "expired", past)
    make(other, "used-old", future, now - timedelta(hours=25))

    create_handoff_code(user, "new")

    labels = set(user.handoff_codes.values_list("client", flat=True))
    assert labels == {"used-recent", "live", "new"}
    assert other.handoff_codes.count() == 2
