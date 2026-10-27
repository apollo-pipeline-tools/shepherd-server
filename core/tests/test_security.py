"""
Regression tests for the access-control holes closed before MVP:
privilege escalation through user edits, unscoped related ids on
create/update, cross-project publish, and internal fields shown to clients.
"""

import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APIClient

from files.tests.factories import FileFactory
from productions.tests.factories import CutUnitFactory, ProjectFactory, VariationFactory
from tasks.models import CheckList, Comment
from tasks.services import finalize_publish
from tasks.tests.factories import TaskFactory, TaskStatusFactory, VersionFactory
from users.tests.factories import (
    AdminRoleFactory,
    ClientRoleFactory,
    SupervisorRoleFactory,
    UserFactory,
)


@pytest.fixture
def api_client():
    return APIClient()


@pytest.fixture
def team_task():
    """A cut-unit task plus a staff user on its project team."""
    task = TaskFactory(cut_unit=CutUnitFactory())
    user = UserFactory()
    task.cut_unit.project.team.add(user)
    return task, user


@pytest.fixture
def client_setup():
    """A client attached to a project with one client-visible task and version."""
    client = UserFactory(role=ClientRoleFactory())
    task = TaskFactory(
        cut_unit=CutUnitFactory(), status=TaskStatusFactory(is_client_allowed=True)
    )
    project = task.cut_unit.project
    project.clients.add(client)
    version = VersionFactory(task=task)
    version.files.add(
        FileFactory(role="publish", project=project),
        FileFactory(role="wip", project=project),
    )
    return client, project, version


# --- user edits: no privilege escalation ---


@pytest.mark.django_db
def test_supervisor_cannot_change_own_role(api_client):
    supervisor = UserFactory(role=SupervisorRoleFactory())
    original_role = supervisor.role
    api_client.force_authenticate(user=supervisor)

    response = api_client.patch(
        reverse("user-detail", args=[supervisor.id]),
        {"role": AdminRoleFactory().id, "first_name": "Renamed"},
    )

    assert response.status_code == status.HTTP_200_OK
    supervisor.refresh_from_db()
    assert supervisor.role == original_role
    assert supervisor.first_name == "Renamed"


@pytest.mark.django_db
def test_supervisor_cannot_edit_another_user(api_client):
    supervisor = UserFactory(role=SupervisorRoleFactory())
    admin = UserFactory(role=AdminRoleFactory())
    api_client.force_authenticate(user=supervisor)

    response = api_client.patch(
        reverse("user-detail", args=[admin.id]), {"is_active": False}
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    admin.refresh_from_db()
    assert admin.is_active


@pytest.mark.django_db
def test_admin_can_change_another_users_role(api_client):
    admin = UserFactory(role=AdminRoleFactory())
    target = UserFactory()
    new_role = SupervisorRoleFactory()
    api_client.force_authenticate(user=admin)

    response = api_client.patch(
        reverse("user-detail", args=[target.id]), {"role": new_role.id}
    )

    assert response.status_code == status.HTTP_200_OK
    target.refresh_from_db()
    assert target.role == new_role


@pytest.mark.django_db
def test_client_cannot_list_users(api_client):
    api_client.force_authenticate(user=UserFactory(role=ClientRoleFactory()))
    response = api_client.get(reverse("user-list"))
    assert response.status_code == status.HTTP_403_FORBIDDEN


# --- tasks: assignment only through assign, parents scoped ---


@pytest.mark.django_db
def test_task_update_ignores_assignee(api_client, team_task):
    task, user = team_task
    api_client.force_authenticate(user=user)

    response = api_client.patch(
        reverse("task-detail", args=[task.id]), {"assignee": [str(user.id)]}
    )

    assert response.status_code == status.HTTP_200_OK
    task.refresh_from_db()
    assert user not in task.assignee.all()


@pytest.mark.django_db
def test_task_cannot_be_moved_to_another_projects_cut_unit(api_client, team_task):
    task, user = team_task
    foreign_cut_unit = CutUnitFactory()  # different project, user not on its team
    api_client.force_authenticate(user=user)

    response = api_client.patch(
        reverse("task-detail", args=[task.id]), {"cut_unit": str(foreign_cut_unit.id)}
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    task.refresh_from_db()
    assert task.cut_unit_id != foreign_cut_unit.id


# --- comments / checklists: scoped on create, task fixed after ---


@pytest.mark.django_db
def test_comment_create_on_out_of_scope_task_is_rejected(api_client, team_task):
    _, user = team_task
    foreign_task = TaskFactory(cut_unit=CutUnitFactory())
    api_client.force_authenticate(user=user)

    response = api_client.post(
        reverse("comment-list"), {"task": str(foreign_task.id), "text": "hi"}
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not Comment.objects.filter(task=foreign_task).exists()


@pytest.mark.django_db
def test_client_cannot_comment_on_task_hidden_from_clients(api_client):
    client = UserFactory(role=ClientRoleFactory())
    hidden_task = TaskFactory(
        cut_unit=CutUnitFactory(), status=TaskStatusFactory(is_client_allowed=False)
    )
    hidden_task.cut_unit.project.clients.add(client)
    api_client.force_authenticate(user=client)

    response = api_client.post(
        reverse("comment-list"), {"task": str(hidden_task.id), "text": "hi"}
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_checklist_create_on_out_of_scope_task_is_rejected(api_client, team_task):
    _, user = team_task
    foreign_task = TaskFactory(cut_unit=CutUnitFactory())
    api_client.force_authenticate(user=user)

    response = api_client.post(
        reverse("checklistitem-list"),
        {"task": str(foreign_task.id), "description": "x"},
    )

    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not CheckList.objects.filter(task=foreign_task).exists()


@pytest.mark.django_db
def test_comment_task_cannot_be_changed_after_create(api_client, team_task):
    task, user = team_task
    other_task = TaskFactory(cut_unit=task.cut_unit)
    comment = Comment.objects.create(task=task, text="x", author=user)
    api_client.force_authenticate(user=user)

    api_client.patch(
        reverse("comment-detail", args=[comment.id]), {"task": str(other_task.id)}
    )

    comment.refresh_from_db()
    assert comment.task_id == task.id


@pytest.mark.django_db
def test_checklist_task_cannot_be_changed_after_create(api_client, team_task):
    task, user = team_task
    other_task = TaskFactory(cut_unit=task.cut_unit)
    item = CheckList.objects.create(task=task, description="x")
    api_client.force_authenticate(user=user)

    api_client.patch(
        reverse("checklistitem-detail", args=[item.id]), {"task": str(other_task.id)}
    )

    item.refresh_from_db()
    assert item.task_id == task.id


@pytest.mark.django_db
def test_version_task_cannot_be_changed(api_client, team_task):
    task, user = team_task
    other_task = TaskFactory(cut_unit=task.cut_unit)
    version = VersionFactory(task=task)
    api_client.force_authenticate(user=user)

    api_client.patch(
        reverse("version-detail", args=[version.id]), {"task": str(other_task.id)}
    )

    version.refresh_from_db()
    assert version.task_id == task.id


# --- publish: files must come from the version's project ---


@pytest.mark.django_db
def test_finalize_rejects_file_from_another_project():
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task)
    foreign = FileFactory(project=ProjectFactory())

    with pytest.raises(ValidationError):
        finalize_publish(version, [foreign.id])
    assert not version.files.exists()


@pytest.mark.django_db
def test_finalize_rejects_file_without_project():
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task)
    legacy = FileFactory(project=None)

    with pytest.raises(ValidationError):
        finalize_publish(version, [legacy.id])


@pytest.mark.django_db
def test_finalize_accepts_file_for_asset_task():
    """Task.project must resolve through Variation.head for asset tasks."""
    task = TaskFactory(asset_variation=VariationFactory())
    version = VersionFactory(task=task)
    f = FileFactory(project=task.asset_variation.head.project)

    result = finalize_publish(version, [f.id])
    assert result.publish_status == "complete"


# --- clients don't see internal fields ---


@pytest.mark.django_db
def test_client_project_response_hides_internal_fields(api_client, client_setup):
    client, project, _ = client_setup
    api_client.force_authenticate(user=client)

    response = api_client.get(reverse("project-detail", args=[project.id]))

    assert response.status_code == status.HTTP_200_OK
    for field in ("root_dir", "render_dir", "storage_mode", "metadata", "team"):
        assert field not in response.data
    assert response.data["name"] == project.name


@pytest.mark.django_db
def test_staff_project_response_keeps_internal_fields(api_client):
    staff = UserFactory()
    project = ProjectFactory()
    project.team.add(staff)
    api_client.force_authenticate(user=staff)

    response = api_client.get(reverse("project-detail", args=[project.id]))

    assert "root_dir" in response.data


@pytest.mark.django_db
def test_client_version_response_hides_file_ids(api_client, client_setup):
    client, _, version = client_setup
    api_client.force_authenticate(user=client)

    response = api_client.get(reverse("version-detail", args=[version.id]))

    assert response.status_code == status.HTTP_200_OK
    assert "files" not in response.data
