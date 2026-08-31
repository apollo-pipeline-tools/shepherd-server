import pytest
from unittest.mock import MagicMock

from core.permissions import IsAdminOrReadOnly, IsSupervisorOrReadOnly
from users.tests.factories import UserFactory, AdminRoleFactory, SupervisorRoleFactory


def _request(method, user):
    request = MagicMock()
    request.method = method
    request.user = user
    return request


@pytest.mark.django_db
def test_is_admin_or_read_only_allows_safe_methods_for_anyone():
    permission = IsAdminOrReadOnly()
    user = UserFactory(role=None)
    assert permission.has_permission(_request("GET", user), None) is True


@pytest.mark.django_db
def test_is_admin_or_read_only_blocks_write_for_non_admin():
    permission = IsAdminOrReadOnly()
    user = UserFactory(role=None)
    assert permission.has_permission(_request("POST", user), None) is False


@pytest.mark.django_db
def test_is_admin_or_read_only_allows_write_for_admin():
    permission = IsAdminOrReadOnly()
    user = UserFactory(role=AdminRoleFactory())
    assert permission.has_permission(_request("POST", user), None) is True


@pytest.mark.django_db
def test_is_supervisor_or_read_only_allows_safe_methods_for_anyone():
    permission = IsSupervisorOrReadOnly()
    user = UserFactory(role=None)
    assert permission.has_permission(_request("GET", user), None) is True


@pytest.mark.django_db
def test_is_supervisor_or_read_only_blocks_write_for_artist():
    permission = IsSupervisorOrReadOnly()
    user = UserFactory(role=None)
    assert permission.has_permission(_request("POST", user), None) is False


@pytest.mark.django_db
def test_is_supervisor_or_read_only_allows_write_for_supervisor():
    permission = IsSupervisorOrReadOnly()
    user = UserFactory(role=SupervisorRoleFactory())
    assert permission.has_permission(_request("POST", user), None) is True


@pytest.mark.django_db
def test_is_supervisor_or_read_only_allows_write_for_admin_via_implied_supervisor():
    permission = IsSupervisorOrReadOnly()
    user = UserFactory(role=AdminRoleFactory())
    assert permission.has_permission(_request("POST", user), None) is True
