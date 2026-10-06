import pytest
from django.urls import reverse
from rest_framework import status

from productions.tests.factories import CutUnitFactory, ProjectFactory
from tasks.models import Comment
from tasks.tests.factories import TaskFactory, TaskStatusFactory
from users.tests.factories import ClientRoleFactory, SupervisorRoleFactory, UserFactory

# --- assign permission ---


@pytest.mark.django_db
def test_assign_self_does_not_require_supervisor(api_client):
    user = UserFactory(role=None)
    user2 = UserFactory(role=None)
    task = TaskFactory(cut_unit=CutUnitFactory())
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])
    print(task.id, user.id)
    response = api_client.post(
        reverse("task-assign", args=[task.id]),
        {"add": [str(user.id)]},
        format="json",
    )
    assert response.status_code == status.HTTP_200_OK
    task.refresh_from_db()
    assert user in task.assignee.all()


@pytest.mark.django_db
def test_assign_others_requires_supervisor(api_client):
    user = UserFactory(role=None)
    target = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    response = api_client.post(
        reverse("task-assign", args=[task.id]), {"add": [str(target.id)]}, format="json"
    )
    print(response.content)
    assert response.status_code == status.HTTP_403_FORBIDDEN
    task.refresh_from_db()
    assert target not in task.assignee.all()


@pytest.mark.django_db
def test_assign_others_succeeds_for_supervisor(api_client):
    supervisor = UserFactory(role=SupervisorRoleFactory())
    target = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    api_client.force_authenticate(user=supervisor)
    task.cut_unit.project.team.set([supervisor])

    response = api_client.post(
        reverse("task-assign", args=[task.id]), {"add": [str(target.id)]}, format="json"
    )
    assert response.status_code == status.HTTP_200_OK
    task.refresh_from_db()
    assert target in task.assignee.all()


@pytest.mark.django_db
def test_assign_mixed_add_self_and_remove_other_requires_supervisor(api_client):
    """Touching even one other user anywhere in add/remove requires supervisor,
    not just when every id in the payload belongs to someone else."""
    user = UserFactory(role=None)
    other = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    task.assignee.add(other)
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    response = api_client.post(
        reverse("task-assign", args=[task.id]),
        {"add": [str(user.id)], "remove": [str(other.id)]},
        format="json",
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


# --- client scoping on Task ---


@pytest.mark.django_db
def test_client_sees_only_client_allowed_tasks_in_their_project(api_client):
    client_user = UserFactory(role=ClientRoleFactory())
    project = ProjectFactory()
    project.clients.add(client_user)
    allowed_status = TaskStatusFactory(is_client_allowed=True)
    blocked_status = TaskStatusFactory(is_client_allowed=False)
    visible_task = TaskFactory(
        cut_unit=CutUnitFactory(project=project), status=allowed_status
    )
    TaskFactory(cut_unit=CutUnitFactory(project=project), status=blocked_status)
    api_client.force_authenticate(user=client_user)

    response = api_client.get(reverse("task-list"))
    assert response.status_code == status.HTTP_200_OK
    results = response.data.get("results", response.data)

    assert {t["id"] for t in results} == {str(visible_task.id)}


@pytest.mark.django_db
def test_client_cannot_retrieve_task_from_unattached_project(api_client):
    client_user = UserFactory(role=ClientRoleFactory())
    allowed_status = TaskStatusFactory(is_client_allowed=True)
    other_task = TaskFactory(
        cut_unit=CutUnitFactory(), status=allowed_status
    )  # different, unattached project
    api_client.force_authenticate(user=client_user)

    response = api_client.get(reverse("task-detail", args=[other_task.id]))
    assert response.status_code == status.HTTP_404_NOT_FOUND


# --- client scoping + force-visibility on Comment ---


@pytest.mark.django_db
def test_client_comment_is_force_visible(api_client):
    client_user = UserFactory(role=ClientRoleFactory())
    project = ProjectFactory()
    project.clients.add(client_user)
    allowed_status = TaskStatusFactory(is_client_allowed=True)
    task = TaskFactory(cut_unit=CutUnitFactory(project=project), status=allowed_status)
    api_client.force_authenticate(user=client_user)

    response = api_client.post(
        reverse("comment-list"), {"task": str(task.id), "text": "looks great!"}
    )
    assert response.status_code == status.HTTP_201_CREATED
    comment = Comment.objects.get(id=response.data["id"])
    assert comment.is_client_visible is True


@pytest.mark.django_db
def test_client_does_not_see_internal_comments(api_client):
    client_user = UserFactory(role=ClientRoleFactory())
    staff_author = UserFactory()
    project = ProjectFactory()
    project.clients.add(client_user)
    allowed_status = TaskStatusFactory(is_client_allowed=True)
    task = TaskFactory(cut_unit=CutUnitFactory(project=project), status=allowed_status)
    internal_comment = Comment.objects.create(
        task=task, text="internal notes", author=staff_author, is_client_visible=False
    )
    visible_comment = Comment.objects.create(
        task=task, text="client feedback", author=staff_author, is_client_visible=True
    )
    api_client.force_authenticate(user=client_user)

    response = api_client.get(reverse("comment-list"))
    assert response.status_code == status.HTTP_200_OK
    results = response.data.get("results", response.data)
    returned_ids = {c["id"] for c in results}
    assert str(visible_comment.id) in returned_ids
    assert str(internal_comment.id) not in returned_ids
