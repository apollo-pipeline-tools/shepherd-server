from unittest.mock import MagicMock

import pytest
from django.contrib.auth.models import AnonymousUser

from core.filters import AccessScopeFilterBackend, _prefixed
from productions.models import Project
from productions.tests.factories import CutUnitFactory, ProjectFactory
from tasks.models import Task
from tasks.tests.factories import TaskFactory, TaskStatusFactory
from users.tests.factories import AdminRoleFactory, ClientRoleFactory, UserFactory


class _FakeView:
    """Minimal stand-in exposing just the two class attributes the backend reads."""

    def __init__(self, paths, extra=None):
        self.client_project_lookup_paths = paths
        self.client_extra_filter = extra or {}


def _request(user):
    req = MagicMock()

    req.user = user

    return req


# --- _prefixed helper ---


def test_prefixed_empty_path_returns_bare_field():
    assert _prefixed("", "clients") == "clients"


def test_prefixed_nonempty_path_joins_with_double_underscore():
    assert _prefixed("cut_unit__project", "clients") == "cut_unit__project__clients"


# --- admin / opt-out / anonymous ---


@pytest.mark.django_db
def test_admin_sees_everything_regardless_of_paths():
    admin = UserFactory(role=AdminRoleFactory())
    ProjectFactory()
    ProjectFactory()
    backend = AccessScopeFilterBackend()
    result = backend.filter_queryset(
        _request(admin), Project.objects.all(), _FakeView([""])
    )
    assert result.count() == 2


@pytest.mark.django_db
def test_no_paths_declared_passes_queryset_through_untouched():
    user = UserFactory(role=None)
    ProjectFactory()
    backend = AccessScopeFilterBackend()
    result = backend.filter_queryset(
        _request(user), Project.objects.all(), _FakeView(None)
    )
    assert result.count() == 1


@pytest.mark.django_db
def test_anonymous_user_falls_through_without_crashing():
    ProjectFactory()
    backend = AccessScopeFilterBackend()
    result = backend.filter_queryset(
        _request(AnonymousUser()), Project.objects.all(), _FakeView([""])
    )
    assert result.count() == 0  # no crash; empty is the safe default


# --- staff (team-based) ---


@pytest.mark.django_db
def test_staff_sees_only_team_projects():
    user = UserFactory(role=None)
    my_project = ProjectFactory()
    my_project.team.add(user)
    ProjectFactory()  # unrelated project, not on team
    backend = AccessScopeFilterBackend()
    result = backend.filter_queryset(
        _request(user), Project.objects.all(), _FakeView([""])
    )
    assert list(result) == [my_project]


# --- client (clients M2M, never team) ---


@pytest.mark.django_db
def test_client_sees_only_attached_projects_not_team_projects():
    client_user = UserFactory(role=ClientRoleFactory())
    my_project = ProjectFactory()
    my_project.clients.add(client_user)
    team_only_project = ProjectFactory()
    team_only_project.team.add(
        client_user
    )  # even if also on team, client branch never checks team

    backend = AccessScopeFilterBackend()
    result = backend.filter_queryset(
        _request(client_user), Project.objects.all(), _FakeView([""])
    )
    assert list(result) == [my_project]


@pytest.mark.django_db
def test_client_extra_filter_is_applied():
    client_user = UserFactory(role=ClientRoleFactory())
    project = ProjectFactory()
    project.clients.add(client_user)
    allowed_status = TaskStatusFactory(is_client_allowed=True)
    blocked_status = TaskStatusFactory(is_client_allowed=False)
    visible_task = TaskFactory(
        cut_unit=CutUnitFactory(project=project), status=allowed_status
    )
    TaskFactory(cut_unit=CutUnitFactory(project=project), status=blocked_status)

    backend = AccessScopeFilterBackend()
    view = _FakeView(
        ["cut_unit__project", "asset_variation__head__project"],
        extra={"status__is_client_allowed": True},
    )
    result = backend.filter_queryset(_request(client_user), Task.objects.all(), view)
    assert list(result) == [visible_task]


@pytest.mark.django_db
def test_client_does_not_see_other_projects_tasks():
    client_user = UserFactory(role=ClientRoleFactory())
    my_project = ProjectFactory()
    my_project.clients.add(client_user)
    other_project = ProjectFactory()
    allowed_status = TaskStatusFactory(is_client_allowed=True)
    my_task = TaskFactory(
        cut_unit=CutUnitFactory(project=my_project), status=allowed_status
    )
    TaskFactory(cut_unit=CutUnitFactory(project=other_project), status=allowed_status)

    backend = AccessScopeFilterBackend()
    view = _FakeView(
        ["cut_unit__project", "asset_variation__head__project"],
        extra={"status__is_client_allowed": True},
    )
    result = backend.filter_queryset(_request(client_user), Task.objects.all(), view)
    assert list(result) == [my_task]
