import pytest
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta
from rest_framework import status
from django.core.files.uploadedfile import SimpleUploadedFile

from users.models import User, Role, Department, JWTToken
from users.tests.factories import (
    UserFactory,
    DepartmentFactory,
    AdminRoleFactory,
    RoleFactory,
)
import os


def _future():
    return timezone.now() + timedelta(days=7)


@pytest.mark.django_db
def test_login_with_username_succeeds(api_client):
    UserFactory(username="frank", password="secrespass123")
    url = reverse("token_obtain_pair")

    response = api_client.post(url, {"username": "frank", "password": "secrespass123"})

    assert response.status_code == status.HTTP_200_OK

    assert "access" in response.data
    assert "refresh" in response.data


@pytest.mark.django_db
def test_login_with_email_succeeds(api_client):
    UserFactory(username="frank", password="secrespass123", email="frank@russo.test")
    url = reverse("token_obtain_pair")

    response = api_client.post(
        url, {"username": "frank@russo.test", "password": "secrespass123"}
    )

    assert response.status_code == status.HTTP_200_OK
    assert "access" in response.data
    assert "refresh" in response.data


@pytest.mark.django_db
def test_login_creates_jwt_token_record(api_client):
    user = UserFactory(
        username="frank", password="secrespass123", email="frank@russo.test"
    )
    url = reverse("token_obtain_pair")

    response = api_client.post(
        url, {"username": "frank@russo.test", "password": "secrespass123"}
    )

    assert response.status_code == status.HTTP_200_OK
    assert JWTToken.objects.filter(
        user=user, is_active=True, refresh_token=response.data.get("refresh")
    ).exists()


@pytest.mark.django_db
def test_login_wrong_password_fails(api_client):
    user = UserFactory(
        username="frank", password="secrespass123", email="frank@russo.test"
    )
    url = reverse("token_obtain_pair")

    response = api_client.post(
        url, {"username": "frank@russo.test", "password": "secrespass"}
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.django_db
def test_refresh_with_valid_token_succeeds(api_client):
    user = UserFactory(
        username="frank", password="secrespass123", email="frank@russo.test"
    )
    url = reverse("token_obtain_pair")

    response = api_client.post(
        url, {"username": "frank@russo.test", "password": "secrespass123"}
    )

    refresh = api_client.post(
        reverse("token_refresh"), {"refresh": response.data["refresh"]}
    )

    assert refresh.status_code == status.HTTP_200_OK
    assert "access" in refresh.data


@pytest.mark.django_db
def test_refresh_with_revoked_token_returns_401(api_client):
    user = UserFactory(
        username="frank", password="secrespass123", email="frank@russo.test"
    )
    url = reverse("token_obtain_pair")

    login = api_client.post(
        url, {"username": "frank@russo.test", "password": "secrespass123"}
    )
    JWTToken.objects.filter(user=user).update(is_active=False)

    response = api_client.post(
        reverse("token_refresh"), {"refresh": login.data["refresh"]}
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.django_db
def test_logout_revokes_single_session(api_client):
    user = UserFactory(
        username="frank", password="secrespass123", email="frank@russo.test"
    )
    url = reverse("token_obtain_pair")

    login = api_client.post(
        url, {"username": "frank@russo.test", "password": "secrespass123"}
    )
    # To add the headers to the client object
    api_client.force_authenticate(user=user)

    logout = api_client.post(reverse("logout"), {"refresh": login.data["refresh"]})
    assert logout.status_code == status.HTTP_204_NO_CONTENT
    assert JWTToken.objects.filter(
        user=user, is_active=False, refresh_token=login.data.get("refresh")
    )


@pytest.mark.django_db
def test_logout_missing_refresh_returns_400(api_client):
    user = UserFactory(
        username="frank", password="secrespass123", email="frank@russo.test"
    )
    api_client.force_authenticate(user=user)

    logout = api_client.post(reverse("logout"), {})
    assert logout.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_me_returns_own_profile(api_client):
    user = UserFactory(
        username="frank", password="secrespass123", email="frank@russo.test"
    )
    api_client.force_authenticate(user=user)
    url = reverse("user-me")
    response = api_client.get(url)
    assert response.status_code == status.HTTP_200_OK
    assert response.data["username"] == user.username


@pytest.mark.django_db
def test_list_users_requires_authentication(api_client):
    user = UserFactory(
        username="frank", password="secrespass123", email="frank@russo.test"
    )
    response = api_client.get(reverse("user-list"))
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.django_db
def test_self_update_can_change_own_name(api_client):
    user = UserFactory(first_name="Old")
    api_client.force_authenticate(user=user)
    response = api_client.patch(
        reverse("user-detail", args=[user.id]), {"first_name": "New"}
    )
    assert response.status_code == status.HTTP_200_OK
    user.refresh_from_db()
    assert user.first_name == "New"


@pytest.mark.django_db
def test_self_update_can_change_own_avatar(api_client):
    user = UserFactory()
    api_client.force_authenticate(user=user)
    avatar_file = SimpleUploadedFile(
        "avatar.png", b"fake-image-bytes", content_type="image/png"
    )

    response = api_client.patch(
        reverse("user-detail", args=[user.id]),
        {"avatar": avatar_file},
        format="multipart",
    )
    assert response.status_code == status.HTTP_200_OK
    user.refresh_from_db()

    assert user.avatar.name.startswith("avatars/")
    os.remove(user.avatar.path)


@pytest.mark.django_db
def test_self_update_cannot_change_own_role(api_client):
    user = UserFactory(role=None)
    api_client.force_authenticate(user=user)
    admin_role = AdminRoleFactory()
    response = api_client.patch(
        reverse("user-detail", args=[user.id]), {"role": admin_role.id}
    )
    # read-only fields in the payload are silently ignored by DRF, not
    # rejected -- request succeeds, the role just doesn't move
    assert response.status_code == status.HTTP_200_OK
    user.refresh_from_db()
    assert user.role_id != admin_role.id


@pytest.mark.django_db
def test_admin_update_can_change_role_and_departments(api_client):
    user = UserFactory(role=AdminRoleFactory())
    artist = UserFactory(role=None)
    role = RoleFactory()
    department = DepartmentFactory()
    api_client.force_authenticate(user=user)
    response = api_client.patch(
        reverse("user-detail", args=[artist.id]),
        {"role": str(role.id), "departments": [str(department.id)]},
    )

    assert response.status_code == status.HTTP_200_OK
    artist.refresh_from_db()
    assert artist.role_id == role.id
    assert department in artist.departments.all()


@pytest.mark.django_db
def test_non_admin_cannot_update_other_user(api_client):
    user = UserFactory(role=None)
    other = UserFactory(first_name="Untouched")
    api_client.force_authenticate(user=user)

    response = api_client.patch(
        reverse("user-detail", args=[other.id]), {"first_name": "Hacked"}
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN
    other.refresh_from_db()
    assert other.first_name == "Untouched"


@pytest.mark.django_db
def test_create_user_requires_admin(api_client):
    user = UserFactory(role=None)
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("user-list"), {"username": "newbie", "email": "newbie@studio.test"}
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_create_user_without_password_sets_unusable_password(api_client):
    admin = UserFactory(role=AdminRoleFactory())
    api_client.force_authenticate(user=admin)

    response = api_client.post(
        reverse("user-list"), {"username": "noob", "email": "noob@studio.test"}
    )
    assert response.status_code == status.HTTP_201_CREATED
    created = User.objects.get(username="noob")
    assert created.has_usable_password() is False


@pytest.mark.django_db
def test_deactivate_requires_admin(api_client):
    user = UserFactory(role=None)
    target = UserFactory()
    api_client.force_authenticate(user=user)
    response = api_client.post(reverse("user-deactivate", args=[target.id]))
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_deactivate_revokes_sessions(api_client):
    admin = UserFactory(role=AdminRoleFactory())
    target = UserFactory()
    JWTToken.objects.create(
        user=target, refresh_token="tok", is_active=True, expires_time=_future()
    )
    api_client.force_authenticate(user=admin)

    response = api_client.post(reverse("user-deactivate", args=[target.id]))
    assert response.status_code == status.HTTP_204_NO_CONTENT
    assert not JWTToken.objects.filter(user=target, is_active=True).exists()
    target.refresh_from_db()
    assert target.is_active is False


@pytest.mark.django_db
def test_set_password_requires_admin(api_client):
    user = UserFactory(role=None)
    target = UserFactory()
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("user-set-password", args=[target.id]), {"password": "newpass123"}
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_set_password_revokes_sessions(api_client):
    admin = UserFactory(role=AdminRoleFactory())
    target = UserFactory()
    JWTToken.objects.create(
        user=target,
        refresh_token="tok",
        is_active=True,
        expires_time=_future(),
    )
    api_client.force_authenticate(user=admin)

    response = api_client.post(
        reverse("user-set-password", args=[target.id]), {"password": "newpass123"}
    )
    assert response.status_code == status.HTTP_204_NO_CONTENT
    assert not JWTToken.objects.filter(user=target, is_active=True).exists()
    target.refresh_from_db()
    assert target.check_password("newpass123")
    assert target.is_active is True


@pytest.mark.django_db
def test_set_password_missing_password_returns_400(api_client):
    admin = UserFactory(role=AdminRoleFactory())
    target = UserFactory()
    api_client.force_authenticate(user=admin)
    response = api_client.post(reverse("user-set-password", args=[target.id]), {})
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_site_defaults_to_studio_and_is_shown_to_the_user(api_client):
    user = UserFactory()
    api_client.force_authenticate(user=user)
    assert api_client.get(reverse("user-me")).json()["site"] == "studio"


@pytest.mark.django_db
def test_site_is_hidden_from_colleagues_but_not_admins(api_client):
    other = UserFactory(site="remote")
    api_client.force_authenticate(user=UserFactory())
    assert "site" not in api_client.get(reverse("user-detail", args=[other.id])).json()
    api_client.force_authenticate(user=UserFactory(role=AdminRoleFactory()))
    assert api_client.get(reverse("user-detail", args=[other.id])).json()["site"] == "remote"


@pytest.mark.django_db
def test_self_update_cannot_change_own_site(api_client):
    user = UserFactory()
    api_client.force_authenticate(user=user)
    response = api_client.patch(reverse("user-detail", args=[user.id]), {"site": "remote"})
    assert response.status_code == status.HTTP_200_OK  # ignored, like role
    user.refresh_from_db()
    assert user.site == "studio"


@pytest.mark.django_db
def test_admin_can_change_a_users_site(api_client):
    user = UserFactory()
    api_client.force_authenticate(user=UserFactory(role=AdminRoleFactory()))
    response = api_client.patch(reverse("user-detail", args=[user.id]), {"site": "remote"})
    assert response.status_code == status.HTTP_200_OK
    user.refresh_from_db()
    assert user.site == "remote"
    bad = api_client.patch(reverse("user-detail", args=[user.id]), {"site": "moon"})
    assert bad.status_code == status.HTTP_400_BAD_REQUEST
