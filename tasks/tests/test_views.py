import sys
import pytest
from unittest import mock
from django.urls import reverse
from rest_framework import status
from tasks.models import Version, Comment, CheckList
from tasks.tests.factories import (
    TaskFactory,
    VersionFactory,
    CommitFactory,
    TaskTypeFactory,
    PriorityLevelFactory,
    TaskStatusFactory,
)
from productions.tests.factories import (
    AssetFactory,
    CutUnitFactory,
    ProjectFactory,
    VariationFactory,
)
from files.tests.factories import FileFactory
from users.tests.factories import (
    SupervisorRoleFactory,
    UserFactory,
    DepartmentFactory,
    RoleFactory,
)


@pytest.mark.django_db
def test_task_serializer_rejects_both_cutunit_and_variation_set(api_client):
    user = UserFactory(role=SupervisorRoleFactory())
    cut_unit = CutUnitFactory()
    variation = VariationFactory()
    cut_unit.project.team.add(user)
    variation.head.project.team.add(user)
    task_type = TaskTypeFactory()
    task_status = TaskStatusFactory()
    priority = PriorityLevelFactory()
    api_client.force_authenticate(user=user)

    response = api_client.post(
        reverse("task-list"),
        {
            "cut_unit": cut_unit.id,
            "asset_variation": variation.id,
            "type": str(task_type.id),
            "status": str(task_status.id),
            "priority": str(priority.id),
        },
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_task_serializer_rejects_neither_cutunit_nor_variation_set(api_client):
    user = UserFactory(role=SupervisorRoleFactory())
    task_type = TaskTypeFactory()
    task_status = TaskStatusFactory()
    priority = PriorityLevelFactory()
    api_client.force_authenticate(user=user)

    response = api_client.post(
        reverse("task-list"),
        {
            "type": str(task_type.id),
            "status": str(task_status.id),
            "priority": str(priority.id),
        },
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_task_assign_adds_and_removes_users(api_client):
    user = UserFactory(role=SupervisorRoleFactory())
    task = TaskFactory(cut_unit=CutUnitFactory())
    to_add = UserFactory()
    already_assigned = UserFactory()
    task.assignee.add(already_assigned)
    task.cut_unit.project.team.set([user])

    api_client.force_authenticate(user=user)

    response = api_client.post(
        reverse("task-assign", args=[task.id]),
        {
            "add": [str(to_add.id)],
            "remove": [str(already_assigned.id)],
        },
        format="json",
    )

    assert response.status_code == status.HTTP_200_OK
    task.refresh_from_db()
    assert {u.id for u in task.assignee.all()} == {to_add.id}


@pytest.mark.django_db
def test_task_watch_self_toggle_subscribes_and_unsubscribes(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    subscribe = api_client.post(reverse("task-watch", args=[task.id]))
    assert subscribe.data["watching"] is True
    assert task.watcher.filter(id=user.id).exists()

    unsubscribe = api_client.post(reverse("task-watch", args=[task.id]))
    assert unsubscribe.data["watching"] is False
    assert not task.watcher.filter(id=user.id).exists()


@pytest.mark.django_db
def test_task_watch_bulk_add_requires_supervisor(api_client):
    user = UserFactory(role=None)
    task = TaskFactory(cut_unit=CutUnitFactory())
    target = UserFactory()
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    response = api_client.post(
        reverse("task-watch", args=[task.id]), {"add": [str(target.id)]}
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_task_watch_bulk_remove_requires_supervisor(api_client):
    user = UserFactory(role=None)
    task = TaskFactory(cut_unit=CutUnitFactory())
    target = UserFactory()
    task.watcher.add(target)
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    response = api_client.post(
        reverse("task-watch", args=[task.id]), {"remove": [str(target.id)]}
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_version_create_reserves_next_number(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    first = api_client.post(reverse("version-list"), {"task": str(task.id)})
    second = api_client.post(reverse("version-list"), {"task": str(task.id)})

    assert first.data["version"] == 1
    assert second.data["version"] == 2


@pytest.mark.django_db
def test_version_create_with_idempotency_key_returns_same_version_on_retry(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    api_client.force_authenticate(user=user)
    key = "11111111-1111-1111-1111-111111111111"
    task.cut_unit.project.team.set([user])

    first = api_client.post(
        reverse("version-list"), {"task": str(task.id)}, HTTP_IDEMPOTENCY_KEY=key
    )
    second = api_client.post(
        reverse("version-list"), {"task": str(task.id)}, HTTP_IDEMPOTENCY_KEY=key
    )

    assert first.status_code == status.HTTP_201_CREATED
    assert second.status_code == status.HTTP_201_CREATED
    assert first.data["id"] == second.data["id"]
    assert Version.objects.filter(task=task).count() == 1


@pytest.mark.django_db
def test_version_update_cannot_set_files_directly(api_client):
    user = UserFactory()
    version = VersionFactory(task=TaskFactory(cut_unit=CutUnitFactory()))
    other_file = FileFactory()
    api_client.force_authenticate(user=user)
    version.task.cut_unit.project.team.set([user])

    response = api_client.patch(
        reverse("version-detail", args=[version.id]), {"files": [str(other_file.id)]}
    )
    assert response.status_code == status.HTTP_200_OK
    version.refresh_from_db()
    assert other_file not in version.files.all()


@pytest.mark.django_db
def test_publish_links_uploaded_files_and_marks_complete(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task)
    f1 = FileFactory(
        upload_status="uploaded",
        save_status="copy_successful",
        project=task.cut_unit.project,
    )
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    response = api_client.post(
        reverse("task-publish", args=[task.id]),
        {
            "version_id": str(version.id),
            "file_ids": [str(f1.id)],
        },
        format="json",
    )
    assert response.status_code == status.HTTP_200_OK
    assert response.data["publish_status"] == "complete"


@pytest.mark.django_db
def test_publish_rejects_files_not_ready(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task)
    f1 = FileFactory(upload_status="uploading", save_status="pending")
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    response = api_client.post(
        reverse("task-publish", args=[task.id]),
        {
            "version_id": str(version.id),
            "file_ids": [str(f1.id)],
        },
    )
    assert response.status_code == status.HTTP_409_CONFLICT


@pytest.mark.django_db
def test_publish_with_idempotency_key_returns_same_result_on_retry(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task)
    f1 = FileFactory(
        upload_status="uploaded",
        save_status="copy_successful",
        project=task.cut_unit.project,
    )
    api_client.force_authenticate(user=user)
    key = "22222222-2222-2222-2222-222222222222"
    task.cut_unit.project.team.set([user])

    first = api_client.post(
        reverse("task-publish", args=[task.id]),
        {
            "version_id": str(version.id),
            "file_ids": [
                str(f1.id),
            ],
        },
        HTTP_IDEMPOTENCY_KEY=key,
        format="json",
    )
    second = api_client.post(
        reverse("task-publish", args=[task.id]),
        {
            "version_id": str(version.id),
            "file_ids": [
                str(f1.id),
            ],
        },
        HTTP_IDEMPOTENCY_KEY=key,
        format="json",
    )
    assert first.status_code == status.HTTP_200_OK
    assert second.status_code == status.HTTP_200_OK

    assert first.json() == second.json()


@pytest.mark.django_db
def test_idempotency_key_does_not_cache_a_failed_response(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task)
    f1 = FileFactory(
        upload_status="uploading", save_status="pending", project=task.cut_unit.project
    )
    api_client.force_authenticate(user=user)
    key = "22222222-2222-2222-2222-222222222222"
    task.cut_unit.project.team.set([user])

    response = api_client.post(
        reverse("task-publish", args=[task.id]),
        {
            "version_id": str(version.id),
            "file_ids": [str(f1.id)],
        },
        HTTP_IDEMPOTENCY_KEY=key,
        format="json",
    )
    f1.save_status = "copy_successful"
    f1.upload_status = "uploaded"
    f1.save()
    second = api_client.post(
        reverse("task-publish", args=[task.id]),
        {
            "version_id": str(version.id),
            "file_ids": [
                str(f1.id),
            ],
        },
        HTTP_IDEMPOTENCY_KEY=key,
        format="json",
    )
    assert response.status_code == status.HTTP_409_CONFLICT
    assert second.status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_generate_path_action_returns_name_and_path(api_client):
    """
    utils.naming's real interface hasn't been verified against this
    codebase (flagged when core.services.generate_path was written), so
    it's mocked entirely via sys.modules injection. This only confirms
    the action correctly delegates to the service and returns its result
    -- not that the real naming service produces correct paths.
    """
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task)
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    fake_naming = mock.MagicMock()
    fake_naming.generate_filename.return_value = "APL_test_v001.ma"
    fake_naming.generate_folder_path.return_value = "/projects/APL/test/v001/"

    with mock.patch.dict(
        sys.modules, {"utils": mock.MagicMock(), "utils.naming": fake_naming}
    ):
        response = api_client.post(
            reverse("task-generate-path-action", args=[task.id]),
            {"version_id": str(version.id), "role": "publish", "file_type": "ma"},
        )

    assert response.status_code == status.HTTP_200_OK
    assert response.data["name"] == "APL_test_v001.ma"
    assert response.data["path"] == "/projects/APL/test/v001/"


@pytest.mark.django_db
def test_generate_path_action_requires_export_name_for_export_role(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task)
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    # fails before reaching utils.naming, so no mocking needed here
    response = api_client.post(
        reverse("task-generate-path-action", args=[task.id]),
        {
            "version_id": str(version.id),
            "role": "export",
            "file_type": "ma",
        },
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_commit_create_assigns_sequential_number(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    first = api_client.post(
        reverse("commit-list"), {"task": str(task.id), "message": "wip1"}
    )
    second = api_client.post(
        reverse("commit-list"), {"task": str(task.id), "message": "wip2"}
    )

    assert first.data["number"] == 1
    assert second.data["number"] == 2


@pytest.mark.django_db
def test_comment_create_sets_author_from_request(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    response = api_client.post(
        reverse("comment-list"), {"task": str(task.id), "text": "looks good"}
    )
    assert response.status_code == status.HTTP_201_CREATED
    assert response.data["author"] == user.id


@pytest.mark.django_db
def test_comment_update_forbidden_for_non_author(api_client):
    author = UserFactory(role=RoleFactory())
    other = UserFactory(role=RoleFactory())
    task = TaskFactory(cut_unit=CutUnitFactory())
    comment = Comment.objects.create(task=task, text="original", author=author)
    api_client.force_authenticate(user=other)
    task.cut_unit.project.team.set([author, other])
    response = api_client.patch(
        reverse("comment-detail", args=[comment.id]), {"text": "edited"}
    )
    print(response.content)
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_comment_reply_sets_parent_and_thread(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    root = Comment.objects.create(task=task, text="root", author=user)
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    response = api_client.post(
        reverse("comment-reply", args=[root.id]), {"text": "a reply"}
    )
    assert response.status_code == status.HTTP_201_CREATED
    reply = Comment.objects.get(id=response.data["id"])
    assert reply.parent_id == root.id
    assert reply.thread_id == root.id


@pytest.mark.django_db
def test_comment_reply_thread_root_propagates_through_nested_replies(api_client):
    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    root = Comment.objects.create(task=task, text="root", author=user)
    api_client.force_authenticate(user=user)
    task.cut_unit.project.team.set([user])

    first_reply = api_client.post(
        reverse("comment-reply", args=[root.id]), {"text": "reply 1"}
    )
    print(first_reply.data)
    first_reply_id = first_reply.data["id"]

    second_reply = api_client.post(
        reverse("comment-reply", args=[first_reply_id]), {"text": "reply 2"}
    )
    nested = Comment.objects.get(id=second_reply.data["id"])

    assert str(nested.parent_id) == first_reply_id
    assert (
        nested.thread_id == root.id
    )  # thread root propagates, not the immediate parent


# --- CheckList ---


@pytest.mark.django_db
def test_checklist_filter_by_task(api_client):
    user = UserFactory()
    task_a = TaskFactory(cut_unit=CutUnitFactory())
    task_b = TaskFactory(cut_unit=CutUnitFactory())
    CheckList.objects.create(task=task_a, description="item a")
    CheckList.objects.create(task=task_b, description="item b")
    api_client.force_authenticate(user=user)
    task_a.cut_unit.project.team.add(user)
    task_b.cut_unit.project.team.add(user)

    response = api_client.get(reverse("checklistitem-list"), {"task": str(task_a.id)})
    assert response.status_code == status.HTTP_200_OK
    descriptions = {item["description"] for item in response.data["results"]}
    assert descriptions == {"item a"}


# --- Studio config viewsets: admin-only write ---


@pytest.mark.django_db
def test_tasktype_create_requires_admin(api_client):
    user = UserFactory(role=None)
    dept = DepartmentFactory()
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("tasktype-list"),
        {
            "name": "Modeling",
            "short_name": "mod",
            "color": "#ffffff",
            "department": str(dept.id),
            "dcc_tool": "maya",
            "type": "production",
            "rank": 1,
        },
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_taskstatus_create_requires_admin(api_client):
    user = UserFactory(role=None)
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("taskstatus-list"),
        {
            "name": "In Progress",
            "short_name": "ip",
            "color": "#ffffff",
            "priority": 1,
        },
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_prioritylevel_create_requires_admin(api_client):
    user = UserFactory(role=None)
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("prioritylevel-list"),
        {
            "name": "High",
            "rank": 1,
            "color": "#ff0000",
        },
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN
