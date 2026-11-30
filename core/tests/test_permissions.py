import pytest
from unittest.mock import MagicMock
from django.urls import get_resolver

from core.permissions import IsAdminOrReadOnly, IsSupervisorOrReadOnly
from users.tests.factories import (
    UserFactory,
    AdminRoleFactory,
    SupervisorRoleFactory,
    ClientRoleFactory,
)
from core.permissions import ActionTierPermission, TIER_CHECKS, is_valid_tier


def routed_actions():
    found = {}

    def walk(patterns):
        for p in patterns:
            if hasattr(p, "url_patterns"):
                walk(p.url_patterns)
                continue
            cb = p.callback
            cls, actions = getattr(cb, "cls", None), getattr(cb, "actions", None)
            if cls and actions:
                found.setdefault(cls, set()).update(actions.values())

    walk(get_resolver().url_patterns)
    return found


def test_every_viewset_declares_tiers():
    missing = [
        c.__name__ for c in routed_actions() if getattr(c, "action_tiers", None) is None
    ]
    assert not missing, f"No action_tiers on: {missing}"


def test_every_routed_action_has_a_tier():
    problems = []
    for cls, actions in routed_actions().items():
        tiers = getattr(cls, "action_tiers", None) or {}
        for a in actions:
            key = "update" if a == "partial_update" and a not in tiers else a
            if key not in tiers:
                problems.append(f"{cls.__name__}.{a}")
    assert not problems, f"Actions without a tier (would default to admin): {problems}"


def test_tier_names_are_valid():
    for cls in routed_actions():
        for a, t in (getattr(cls, "action_tiers", None) or {}).items():
            assert is_valid_tier(t), f"{cls.__name__}.{a} -> unknown tier {t!r}"


def test_permission_class_is_installed():
    bad = [
        c.__name__
        for c in routed_actions()
        if ActionTierPermission not in getattr(c, "permission_classes", [])
    ]
    assert (
        not bad
    ), f"ActionTierPermission missing on: {bad} (or set it as DEFAULT_PERMISSION_CLASSES)"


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


@pytest.mark.django_db
@pytest.mark.parametrize("role_factory, allowed", [(None, True), (ClientRoleFactory, False)])
def test_view_without_action_tiers_is_staff_only(role_factory, allowed):
    user = UserFactory(role=role_factory() if role_factory else None)
    request = MagicMock(user=user)
    view = MagicMock(spec=[])  # no action_tiers attribute
    assert ActionTierPermission().has_permission(request, view) is allowed
