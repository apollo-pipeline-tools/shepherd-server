import pytest
from django.urls import reverse
from rest_framework import status
from naming import resolve_path
from tasks.models import Version, Comment, CheckList
from tasks.tests.scenarios import shot_version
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
    user = UserFactory(role=SupervisorRoleFactory())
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
    )
    assert response.status_code == status.HTTP_409_CONFLICT
    assert second.status_code == status.HTTP_200_OK


def _gen(api_client, task, version, **data):
    return api_client.post(
        reverse("task-generate-path-action", args=[task.id]),
        {"version_id": str(version.id), **data},
    )


@pytest.fixture
def gen_setup(api_client):
    version = shot_version()
    user = UserFactory()
    api_client.force_authenticate(user=user)
    version.task.project.team.set([user])
    return version.task, version


@pytest.mark.django_db
def test_generate_path_action_returns_relative_name_directory_and_path(
    api_client, gen_setup
):
    task, version = gen_setup
    response = _gen(api_client, task, version, role="publish", file_type="MA")
    assert response.status_code == status.HTTP_200_OK
    expected = resolve_path(
        task, role="publish", ext="ma", version_number=version.version
    )
    assert response.data == {
        "name": expected.filename,
        "directory": expected.directory,
        "path": expected.path,
        "method": "http",  # no platform: nothing to write to directly
    }
    assert not response.data["path"].startswith("/")
    assert response.data["path"] == f"{response.data['directory']}/{response.data['name']}"
    assert "prj" in response.data["name"] and "sh010" in response.data["path"]


@pytest.mark.django_db
def test_generate_path_action_passes_suffix_and_export_name(api_client, gen_setup):
    task, version = gen_setup
    r = _gen(api_client, task, version, role="publish", file_type="ma", suffix="Diffuse")
    assert r.status_code == status.HTTP_200_OK
    assert r.data["name"].endswith("_diffuse.ma")
    r = _gen(
        api_client, task, version, role="export", file_type="ma", export_name="camera"
    )
    assert r.status_code == status.HTTP_200_OK
    assert "camera" in r.data["path"]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "data",
    [
        {"role": "wip", "file_type": "ma"},
        {"role": "master", "file_type": "ma"},
        {"role": "publish", "file_type": "xyz"},
        {"role": "publish", "file_type": ""},
        {"role": "export", "file_type": "ma"},  # export_name is required by the rules
        {"role": "publish", "file_type": "ma", "suffix": "bad name"},
        {"role": "export", "file_type": "ma", "export_name": "../x"},
    ],
)
def test_generate_path_action_rejects_bad_input(api_client, gen_setup, data):
    task, version = gen_setup
    assert _gen(api_client, task, version, **data).status_code == 400


@pytest.mark.django_db
def test_generate_path_action_version_of_another_task_is_404(api_client, gen_setup):
    task, _ = gen_setup
    other = VersionFactory(task=TaskFactory(cut_unit=task.cut_unit))
    response = _gen(api_client, task, other, role="publish", file_type="ma")
    assert response.status_code == status.HTTP_404_NOT_FOUND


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


@pytest.mark.django_db
def test_generate_path_without_platform_has_no_absolute_path(api_client, gen_setup):
    task, version = gen_setup
    response = _gen(api_client, task, version, role="publish", file_type="ma")
    assert "absolute_path" not in response.json()


@pytest.mark.django_db
def test_generate_path_windows_absolute_path_uses_the_drive_and_backslashes(api_client, gen_setup):
    task, version = gen_setup
    response = _gen(api_client, task, version, role="publish", file_type="ma", platform="windows")
    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert body["absolute_path"] == "P:\\" + "prj\\" + body["path"].replace("/", "\\")
    assert body["absolute_path"].startswith("P:\\prj\\film\\sh010")
    assert "/" not in body["absolute_path"]
    assert "\\" not in body["path"]  # the relative path itself is unchanged


@pytest.mark.django_db
@pytest.mark.parametrize("platform,root", [("linux", "/mnt/prod"), ("darwin", "/Volumes/prod")])
def test_generate_path_posix_absolute_path(api_client, gen_setup, platform, root):
    task, version = gen_setup
    body = _gen(api_client, task, version, role="publish", file_type="ma", platform=platform).json()
    assert body["absolute_path"] == f"{root}/prj/{body['path']}"


@pytest.mark.django_db
def test_generate_path_unknown_platform_is_400(api_client, gen_setup):
    task, version = gen_setup
    response = _gen(api_client, task, version, role="publish", file_type="ma", platform="amiga")
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_generate_path_absolute_path_follows_the_settings(api_client, gen_setup, settings):
    settings.CLIENT_STORAGE_ROOTS = {"windows": "Z:\\studio\\", "linux": "/"}
    task, version = gen_setup
    win = _gen(api_client, task, version, role="publish", file_type="ma", platform="windows").json()
    assert win["absolute_path"].startswith("Z:\\studio\\prj\\")
    lin = _gen(api_client, task, version, role="publish", file_type="ma", platform="linux").json()
    assert lin["absolute_path"].startswith("/prj/film/")
    assert _gen(api_client, task, version, role="publish", file_type="ma", platform="darwin").status_code == 400


# --- POST /commits/ idempotency ---


def _commit_setup(api_client):
    from users.tests.factories import UserFactory

    user = UserFactory()
    task = TaskFactory(cut_unit=CutUnitFactory())
    task.cut_unit.project.team.set([user])
    api_client.force_authenticate(user=user)
    return task


@pytest.mark.django_db
def test_commit_create_same_idempotency_key_returns_same_commit_and_counts_once(api_client):
    from tasks.models import Commit, CommitCounter

    task = _commit_setup(api_client)
    body = {"task": str(task.id), "message": "wip"}
    key = "22222222-2222-2222-2222-222222222222"

    first = api_client.post(reverse("commit-list"), body, HTTP_IDEMPOTENCY_KEY=key)
    second = api_client.post(reverse("commit-list"), body, HTTP_IDEMPOTENCY_KEY=key)

    assert first.status_code == second.status_code == status.HTTP_201_CREATED
    assert first.json() == second.json()
    assert first.json()["number"] == 1
    assert Commit.objects.filter(task=task).count() == 1
    assert CommitCounter.objects.get(task=task).current == 1


@pytest.mark.django_db
def test_commit_create_different_key_makes_a_new_commit(api_client):
    from tasks.models import Commit, CommitCounter

    task = _commit_setup(api_client)
    body = {"task": str(task.id), "message": "wip"}

    first = api_client.post(reverse("commit-list"), body, HTTP_IDEMPOTENCY_KEY="key-a")
    second = api_client.post(reverse("commit-list"), body, HTTP_IDEMPOTENCY_KEY="key-b")

    assert first.json()["id"] != second.json()["id"]
    assert [first.json()["number"], second.json()["number"]] == [1, 2]
    assert Commit.objects.filter(task=task).count() == 2
    assert CommitCounter.objects.get(task=task).current == 2


@pytest.mark.django_db
def test_commit_create_without_key_is_not_deduplicated(api_client):
    from tasks.models import Commit

    task = _commit_setup(api_client)
    body = {"task": str(task.id), "message": "wip"}
    api_client.post(reverse("commit-list"), body)
    api_client.post(reverse("commit-list"), body)
    assert Commit.objects.filter(task=task).count() == 2
