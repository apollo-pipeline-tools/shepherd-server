"""Publish and master error bodies: {"detail": <plain message>, "code": ...}."""

import uuid

import pytest
from django.urls import reverse
from rest_framework import status

from files.tests.factories import FileFactory
from productions.tests.factories import CutUnitFactory
from tasks.services import reserve_commit
from tasks.tests.factories import TaskFactory, VersionFactory
from users.tests.factories import SupervisorRoleFactory, UserFactory


@pytest.fixture
def setup(api_client):
    task = TaskFactory(cut_unit=CutUnitFactory())
    user = UserFactory(role=SupervisorRoleFactory())
    task.cut_unit.project.team.add(user)
    api_client.force_authenticate(user=user)
    return task, VersionFactory(task=task), user


def _ready_publish(task, **kw):
    return FileFactory(
        role="publish", task=task, project=task.cut_unit.project,
        upload_status="uploaded", save_status="copy_successful", **kw,
    )


def _publish(api_client, task, version, **body):
    return api_client.post(
        reverse("task-publish", args=[task.id]), {"version_id": str(version.id), **body}
    )


def _assert_error(response, code, http_status):
    assert response.status_code == http_status, response.json()
    body = response.json()
    assert body["code"] == code
    assert isinstance(body["detail"], str) and body["detail"]
    assert not body["detail"].startswith("[")  # not str() of a ValidationError list


@pytest.mark.django_db
def test_unknown_file_ids_is_400_unknown_files(api_client, setup):
    task, version, _ = setup
    response = _publish(api_client, task, version, file_ids=[str(uuid.uuid4())])
    _assert_error(response, "unknown_files", status.HTTP_400_BAD_REQUEST)


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["not-a-uuid", "unknown", "other-task"])
def test_bad_commit_id_is_400_invalid_commit(api_client, setup, kind):
    task, version, user = setup
    f = _ready_publish(task)
    commit_id = {
        "not-a-uuid": "not-a-uuid",
        "unknown": str(uuid.uuid4()),
        "other-task": str(reserve_commit(TaskFactory(cut_unit=task.cut_unit), user).id),
    }[kind]
    response = _publish(api_client, task, version, file_ids=[str(f.id)], commit_id=commit_id)
    _assert_error(response, "invalid_commit", status.HTTP_400_BAD_REQUEST)


@pytest.mark.django_db
def test_files_not_uploaded_is_409_files_not_ready(api_client, setup):
    task, version, _ = setup
    f = FileFactory(
        role="publish", task=task, project=task.cut_unit.project,
        upload_status="uploading", save_status="pending",
    )
    _assert_error(
        _publish(api_client, task, version, file_ids=[str(f.id)]),
        "files_not_ready", status.HTTP_409_CONFLICT,
    )


@pytest.mark.django_db
@pytest.mark.parametrize("publishes", [0, 2])
def test_not_exactly_one_publish_file_is_409_files_not_ready(api_client, setup, publishes):
    task, version, _ = setup
    files = [_ready_publish(task) for _ in range(publishes)] or [
        FileFactory(
            role="export", task=task, project=task.cut_unit.project,
            upload_status="uploaded", save_status="copy_successful",
        )
    ]
    response = _publish(api_client, task, version, file_ids=[str(f.id) for f in files])
    _assert_error(response, "files_not_ready", status.HTTP_409_CONFLICT)


@pytest.mark.django_db
def test_commit_linked_to_another_version_is_409_commit_linked(api_client, setup):
    task, version, user = setup
    commit = reserve_commit(task, user)
    commit.version = VersionFactory(task=task)
    commit.save()
    f = _ready_publish(task)
    response = _publish(
        api_client, task, version, file_ids=[str(f.id)], commit_id=str(commit.id)
    )
    _assert_error(response, "commit_linked", status.HTTP_409_CONFLICT)


@pytest.mark.django_db
def test_other_finalize_failures_are_409_with_a_plain_message(api_client, setup):
    task, version, _ = setup
    foreign = FileFactory(
        role="publish", upload_status="uploaded", save_status="copy_successful"
    )  # another project
    response = _publish(api_client, task, version, file_ids=[str(foreign.id)])
    assert response.status_code == status.HTTP_409_CONFLICT
    body = response.json()
    assert body["code"] == "invalid" and not body["detail"].startswith("[")


@pytest.mark.django_db
def test_master_rollback_to_an_incomplete_version_is_409_version_not_ready(api_client, setup):
    task, version, _ = setup  # still "pending"
    response = api_client.post(
        reverse("task-master", args=[task.id]), {"version_id": str(version.id)}
    )
    _assert_error(response, "version_not_ready", status.HTTP_409_CONFLICT)


@pytest.mark.django_db
def test_master_rollback_with_publish_not_copied_is_409_version_not_ready(api_client, setup):
    task, version, _ = setup
    version.publish_status = "complete"
    version.save()
    version.files.add(
        FileFactory(
            role="publish", task=task, project=task.cut_unit.project,
            upload_status="uploaded", save_status="copy_failed",
        )
    )
    response = api_client.post(
        reverse("task-master", args=[task.id]), {"version_id": str(version.id)}
    )
    _assert_error(response, "version_not_ready", status.HTTP_409_CONFLICT)


# --- version tiers and order ---


@pytest.mark.django_db
@pytest.mark.parametrize(
    "name,method,body",
    [
        ("version-detail", "patch", {"status": None}),
        ("version-detail", "put", {}),
        ("version-export-to-library", "post", {}),
    ],
)
def test_version_writes_are_supervisor_only(api_client, setup, name, method, body):
    task, version, _ = setup
    staff = UserFactory()
    task.cut_unit.project.team.add(staff)
    api_client.force_authenticate(user=staff)
    response = getattr(api_client, method)(reverse(name, args=[version.id]), body)
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_supervisor_can_update_a_version_and_staff_can_still_read(api_client, setup):
    task, version, supervisor = setup
    url = reverse("version-detail", args=[version.id])
    assert api_client.patch(url, {"thumbnail": None}).status_code == status.HTTP_200_OK
    export = api_client.post(reverse("version-export-to-library", args=[version.id]))
    assert export.status_code == status.HTTP_501_NOT_IMPLEMENTED
    staff = UserFactory()
    task.cut_unit.project.team.add(staff)
    api_client.force_authenticate(user=staff)
    assert api_client.get(url).status_code == status.HTTP_200_OK
    assert api_client.get(reverse("version-files", args=[version.id])).status_code == 200


@pytest.mark.django_db
def test_versions_list_newest_first(api_client, setup):
    task, _, _ = setup
    for n in (7, 9, 8):
        VersionFactory(task=task, version=n)
    response = api_client.get(reverse("version-list"), {"task": str(task.id)})
    numbers = [v["version"] for v in response.json()["results"]]
    assert {7, 8, 9} <= set(numbers) and len(numbers) == 4
    assert numbers == sorted(numbers, reverse=True)
