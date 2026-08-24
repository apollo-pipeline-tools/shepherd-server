import pytest

from users.models import User, Role, Department
from users.tests.factories import (
    UserFactory,
    RoleFactory,
    DepartmentFactory,
    AdminRoleFactory,
    SupervisorRoleFactory,
)


@pytest.mark.django_db
def test_create_user_hashes_password():
    user = User.objects.create_user(
        username="bob", email="bob@teststudio.test", password="secretpass123"
    )
    assert user.password != "secretpass123"
    assert user.check_password("secretpass123")


@pytest.mark.django_db
def test_create_user_without_password_sets_unusable_password():
    user = User.objects.create_user(username="bob", email="bob@teststudio.test")
    assert user.has_usable_password() is False


@pytest.mark.django_db
def test_create_superuser_sets_staff_and_superuser_flags():
    user = User.objects.create_superuser(username="bob", email="bob@teststudio.test")
    assert user.is_superuser is True
    assert user.is_staff is True


@pytest.mark.django_db
def test_user_str_returns_email():
    user = User.objects.create_user(
        username="bob", email="bob@teststudio.test", password="secretpass123"
    )
    assert str(user) == user.email


def test_get_full_name_strips_whitespace():
    empty = User(first_name="", last_name="")
    assert empty.get_full_name() == ""

    first_only = User(first_name="Jane", last_name="")
    assert first_only.get_full_name() == "Jane"

    first_only = User(first_name="Jane   ", last_name="       ")
    assert first_only.get_full_name() == "Jane"


@pytest.mark.django_db
def test_is_admin_true_when_role_is_admin():
    user = UserFactory(role=AdminRoleFactory())
    assert user.is_admin is True


@pytest.mark.django_db
def test_is_admin_false_when_no_role():
    user = UserFactory(role=None)
    assert user.is_admin is False


@pytest.mark.django_db
def test_is_supervisor_true_when_role_is_supervisor():
    user = UserFactory(role=SupervisorRoleFactory())
    assert user.is_supervisor is True


@pytest.mark.django_db
def test_is_supervisor_true_when_role_is_admin():
    user = UserFactory(role=AdminRoleFactory())
    assert user.is_supervisor is True


@pytest.mark.django_db
def test_is_supervisor_false_for_plain_artist_role():
    user = UserFactory(role=RoleFactory())
    assert user.is_supervisor is False


@pytest.mark.django_db
def test_deactivate_sets_is_active_false():
    user = UserFactory(role=RoleFactory())
    user.deactivate()
    assert user.is_active is False
