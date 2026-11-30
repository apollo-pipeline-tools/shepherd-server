import pytest
from datetime import timedelta
from django.utils import timezone

from users.models import User, JWTToken
from users.services import revoke_all_sessions, create_user_account
from users.tests.factories import UserFactory, DepartmentFactory


def _future():
    return timezone.now() + timedelta(days=7)


@pytest.mark.django_db
def test_revoke_all_sessions_deactivates_all_active_tokens():
    user = UserFactory()
    JWTToken.objects.create(
        user=user, refresh_token="token1", is_active=True, expires_time=_future()
    )
    JWTToken.objects.create(
        user=user, refresh_token="token2", is_active=True, expires_time=_future()
    )

    revoke_all_sessions(user)

    assert not JWTToken.objects.filter(user=user, is_active=True).exists()


@pytest.mark.django_db
def test_revoke_all_sessions_keeps_the_user_active():
    user = UserFactory()
    revoke_all_sessions(user)
    user.refresh_from_db()
    assert user.is_active is True


@pytest.mark.django_db
def test_revoke_all_sessions_ignores_already_inactive_tokens():
    user = UserFactory()
    token = JWTToken.objects.create(
        user=user, refresh_token="token1", is_active=False, expires_time=_future()
    )

    revoke_all_sessions(user)
    token.refresh_from_db()

    assert token.is_active is False


@pytest.mark.django_db
def test_revoke_all_sessions_does_not_affect_other_users_tokens():
    user1 = UserFactory()
    user2 = UserFactory()

    JWTToken.objects.create(
        user=user1, refresh_token="token1", is_active=True, expires_time=_future()
    )
    JWTToken.objects.create(
        user=user2, refresh_token="token2", is_active=True, expires_time=_future()
    )
    revoke_all_sessions(user1)

    assert not JWTToken.objects.filter(user=user1, is_active=True).exists()
    assert JWTToken.objects.filter(user=user2, is_active=True).exists()


@pytest.mark.django_db
def test_create_user_account_hashes_password():
    user = create_user_account(
        username="dana", email="dana@studio.test", password="secret123"
    )
    assert user.check_password("secret123")


@pytest.mark.django_db
def test_create_user_account_sets_departments():
    dept = DepartmentFactory()
    user = create_user_account(
        username="eli",
        email="eli@studio.test",
        password="secret123",
        departments=[dept],
    )
    assert dept in user.departments.all()
