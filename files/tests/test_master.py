import hashlib
import threading
from types import SimpleNamespace

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.urls import reverse
from rest_framework import status

from files.models import File
from files.services import PublishExistsError, upload_file
from files.storage import CopyError
from files.tests.factories import FileFactory
from tasks.models import Version
from tasks.services import finalize_publish, reserve_commit
from tasks.tests.factories import VersionFactory
from tasks.tests.scenarios import shot_version
from users.tests.factories import ClientRoleFactory, RoleFactory, SupervisorRoleFactory, UserFactory


def _sha(content):
    return hashlib.sha256(content).hexdigest()


@pytest.fixture
def env(settings, tmp_path, django_capture_on_commit_callbacks):
    """One task on a shot, version 1 reserved, inline copy into tmp_path/prj."""
    settings.FILE_STAGING_ROOT = str(tmp_path / "staging")
    settings.FILE_COPY_MODE = "inline"
    v1 = shot_version(root_dir="prj")
    return SimpleNamespace(
        task=v1.task,
        v1=v1,
        root=tmp_path / "prj",
        capture=django_capture_on_commit_callbacks,
    )


def new_version(env, number):
    return VersionFactory(task=env.task, version=number)


def upload(env, version, content, name="scene.ma", role="publish", **kw):
    user = version.person
    if role == "preview":  # previews belong to a commit, not a version
        kw["commit"] = reserve_commit(version.task, user)
        version = None
    with env.capture(execute=True):
        return upload_file(
            uploaded_file=SimpleUploadedFile(name, content),
            version=version,
            role=role,
            file_type_name="ma",
            declared_hash=_sha(content),
            user=user,
            **kw,
        )[0]


def publish(env, version, content, name="scene.ma"):
    """Upload a publish file for the version and finalize it."""
    f = upload(env, version, content, name)
    with env.capture(execute=True):
        finalize_publish(version, [f.id])
    return f


def master_of(env):
    return File.objects.get(task=env.task, role="master", deleted_at__isnull=True)


def master_bytes(env):
    return (env.root / master_of(env).path).read_bytes()


def version_of(master):
    return list(master.versions.values_list("version", flat=True))


@pytest.mark.django_db
def test_first_publish_creates_master_with_that_versions_bytes(env):
    p1 = publish(env, env.v1, b"v1 bytes")
    master = master_of(env)
    assert master.path.endswith("pub/master/" + master.name)
    assert master.name.endswith("_master.ma")  # no suffix, no version
    assert master_bytes(env) == b"v1 bytes"
    assert master.source == p1
    assert (master.role, master.project, master.task) == (
        "master",
        env.task.project,
        env.task,
    )
    assert master.save_status == "copy_successful" and master.upload_status == "uploaded"
    assert version_of(master) == [1]


@pytest.mark.django_db
def test_second_publish_updates_the_same_row_and_relinks(env):
    publish(env, env.v1, b"v1 bytes")
    first_id = master_of(env).id
    publish(env, new_version(env, 2), b"v2 bytes")
    master = master_of(env)
    assert master.id == first_id
    assert File.objects.filter(task=env.task, role="master").count() == 1
    assert master_bytes(env) == b"v2 bytes"
    assert version_of(master) == [2]


@pytest.mark.django_db
def test_same_hash_republish_does_not_copy_again(env, monkeypatch):
    publish(env, env.v1, b"same")
    v2 = new_version(env, 2)
    p2 = upload(env, v2, b"same")
    calls = []
    import files.storage as st

    real = st.copy_to_temp
    monkeypatch.setattr(
        st, "copy_to_temp", lambda *a, **k: calls.append(a) or real(*a, **k)
    )
    with env.capture(execute=True):
        finalize_publish(v2, [p2.id])
    master = master_of(env)
    assert calls == []
    assert master.source == p2 and version_of(master) == [2]


@pytest.mark.django_db
def test_extension_change_updates_path_and_leaves_old_file(env, caplog):
    publish(env, env.v1, b"ascii scene", name="scene.ma")
    old = master_of(env)
    old_path = old.path
    publish(env, new_version(env, 2), b"binary scene", name="scene.mb")
    master = master_of(env)
    assert master.id == old.id
    assert master.path != old_path and master.path.endswith(".mb")
    assert (env.root / master.path).read_bytes() == b"binary scene"
    assert (env.root / old_path).read_bytes() == b"ascii scene"  # left on disk
    assert old_path in caplog.text


@pytest.mark.django_db
def test_finalize_older_version_after_newer_keeps_newer_master(env):
    v3, v4 = new_version(env, 3), new_version(env, 4)
    p3 = upload(env, v3, b"v3 bytes")
    publish(env, v4, b"v4 bytes")
    with env.capture(execute=True):
        finalize_publish(v3, [p3.id])
    assert master_bytes(env) == b"v4 bytes"
    assert version_of(master_of(env)) == [4]
    assert v3.files.filter(role="master").count() == 0


@pytest.fixture
def supervisor_client(api_client, env):
    user = UserFactory(role=SupervisorRoleFactory())
    env.task.project.team.add(user)
    api_client.force_authenticate(user=user)
    return api_client


def _rollback(client, env, version):
    return client.post(
        reverse("task-master", args=[env.task.id]), {"version_id": str(version.id)}
    )


@pytest.mark.django_db
def test_rollback_restores_old_bytes_without_any_upload(env, supervisor_client):
    publish(env, env.v1, b"v1 bytes")
    publish(env, new_version(env, 2), b"v2 bytes")
    files_before = File.objects.count()
    with env.capture(execute=True):
        response = _rollback(supervisor_client, env, env.v1)
    assert response.status_code == status.HTTP_200_OK, response.json()
    assert File.objects.count() == files_before
    master = master_of(env)
    assert response.data["id"] == str(master.id)
    assert master_bytes(env) == b"v1 bytes"
    assert version_of(master) == [1]


@pytest.mark.django_db
def test_manual_rollback_to_a_version_finalized_late_works(env, supervisor_client):
    v3, v4 = new_version(env, 3), new_version(env, 4)
    p3 = upload(env, v3, b"v3 bytes")
    publish(env, v4, b"v4 bytes")
    with env.capture(execute=True):
        finalize_publish(v3, [p3.id])
    assert master_bytes(env) == b"v4 bytes"
    with env.capture(execute=True):
        assert _rollback(supervisor_client, env, v3).status_code == 200
    assert master_bytes(env) == b"v3 bytes"
    assert version_of(master_of(env)) == [3]


@pytest.mark.django_db
def test_rollback_by_staff_is_forbidden(api_client, env):
    publish(env, env.v1, b"v1 bytes")
    staff = UserFactory(role=RoleFactory())
    env.task.project.team.add(staff)
    api_client.force_authenticate(user=staff)
    assert _rollback(api_client, env, env.v1).status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_rollback_to_version_of_another_task_is_404(env, supervisor_client):
    other = VersionFactory(task=shot_version(project_code="other").task)
    assert _rollback(supervisor_client, env, other).status_code == 404


@pytest.mark.django_db
def test_rollback_to_an_incomplete_version_is_409(env, supervisor_client):
    publish(env, env.v1, b"v1 bytes")
    v2 = new_version(env, 2)
    upload(env, v2, b"v2 bytes")  # uploaded, never finalized
    response = _rollback(supervisor_client, env, v2)
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["code"] == "version_not_ready"
    assert master_bytes(env) == b"v1 bytes"


@pytest.mark.django_db
def test_rollback_when_publish_copy_not_successful_is_409(env, supervisor_client):
    p1 = publish(env, env.v1, b"v1 bytes")
    File.objects.filter(pk=p1.pk).update(save_status="copy_failed")
    response = _rollback(supervisor_client, env, env.v1)
    assert response.status_code == 409
    assert response.json()["code"] == "version_not_ready"
    assert not response.json()["detail"].startswith("[")  # a plain message


@pytest.mark.django_db
def test_master_copy_failure_marks_only_the_master_failed(env, monkeypatch):
    import files.storage as st

    real = st.copy_to_temp

    def fail_for_master(src, dest, expected_hash):
        if "/master/" in dest:
            raise CopyError(f"disk on fire writing {dest}")
        return real(src, dest, expected_hash)

    monkeypatch.setattr(st, "copy_to_temp", fail_for_master)
    p1 = publish(env, env.v1, b"v1 bytes")
    env.v1.refresh_from_db()
    master = master_of(env)
    assert master.save_status == "copy_failed"
    assert env.v1.publish_status == "complete"
    p1.refresh_from_db()
    assert p1.save_status == "copy_successful"


@pytest.mark.django_db
def test_master_copy_needs_a_copied_source(env):
    p1 = publish(env, env.v1, b"v1 bytes")
    File.objects.filter(pk=p1.pk).update(save_status="copy_failed")
    master = master_of(env)
    master.save_status = "pending"
    master.save()
    from files.services import run_copy_inline

    run_copy_inline(master)
    master.refresh_from_db()
    assert master.save_status == "copy_failed"


@pytest.mark.django_db
def test_second_publish_file_on_a_version_is_refused(env):
    upload(env, env.v1, b"one", suffix="a")
    with pytest.raises(PublishExistsError):
        upload(env, env.v1, b"two", suffix="b")
    assert File.objects.filter(role="publish").count() == 1


@pytest.mark.django_db
def test_second_publish_upload_over_api_returns_publish_exists(api_client, env):
    user = UserFactory()
    env.task.project.team.add(user)
    api_client.force_authenticate(user=user)

    def post(content, suffix):
        return api_client.post(
            reverse("file-upload"),
            {
                "version_id": str(env.v1.id),
                "role": "publish",
                "file_type_name": "ma",
                "hash": _sha(content),
                "file": SimpleUploadedFile("scene.ma", content),
                "suffix": suffix,
            },
            format="multipart",
        )

    first = post(b"one", "a")
    assert first.status_code == 201
    second = post(b"two", "b")
    assert second.status_code == status.HTTP_409_CONFLICT
    assert second.json()["code"] == "publish_exists"
    assert post(b"one", "a").status_code == 200  # dedup hit on the same file is fine, nothing created


@pytest.mark.django_db
def test_finalize_without_a_publish_file_is_refused(env):
    preview = upload(env, env.v1, b"movie", role="preview")
    with pytest.raises(ValidationError, match="exactly one publish"):
        finalize_publish(env.v1, [preview.id])
    with pytest.raises(ValidationError, match="exactly one publish"):
        finalize_publish(env.v1, [])


@pytest.mark.django_db
def test_publish_endpoint_with_no_publish_file_returns_409(api_client, env):
    preview = upload(env, env.v1, b"movie", role="preview")
    user = UserFactory()
    env.task.project.team.add(user)
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("task-publish", args=[env.task.id]),
        {"version_id": str(env.v1.id), "file_ids": [str(preview.id)]},
    )
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["code"] == "files_not_ready"


@pytest.mark.django_db
def test_finalize_is_still_idempotent_with_a_master_linked(env):
    p1 = publish(env, env.v1, b"v1 bytes")
    assert finalize_publish(env.v1, [p1.id]).publish_status == "complete"


@pytest.mark.django_db
def test_client_sees_master_only_when_task_status_is_client_allowed(api_client, env):
    publish(env, env.v1, b"v1 bytes")
    master = master_of(env)
    client = UserFactory(role=ClientRoleFactory())
    env.task.project.clients.add(client)
    api_client.force_authenticate(user=client)

    def visible():
        results = api_client.get(reverse("file-list")).json()["results"]
        return {f["id"] for f in results}

    env.task.status.is_client_allowed = False
    env.task.status.save()
    assert str(master.id) not in visible()

    env.task.status.is_client_allowed = True
    env.task.status.save()
    assert str(master.id) in visible()


@pytest.mark.django_db(transaction=True)
def test_concurrent_finalize_of_two_versions_leaves_one_master_on_the_higher(env):
    v2, v3 = new_version(env, 2), new_version(env, 3)
    uploads = {v2.pk: upload(env, v2, b"v2 bytes"), v3.pk: upload(env, v3, b"v3 bytes")}
    barrier = threading.Barrier(2)
    errors = []

    def worker(pk):
        try:
            version = Version.objects.get(pk=pk)
            barrier.wait()
            finalize_publish(version, [uploads[pk].id])
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(pk,)) for pk in uploads]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    assert File.objects.filter(task=env.task, role="master").count() == 1
    master = master_of(env)
    assert version_of(master) == [3]
    assert master.source == uploads[v3.pk]
    assert master_bytes(env) == b"v3 bytes"


@pytest.mark.django_db
def test_stale_v2_callback_firing_after_v3_committed_changes_nothing(env):
    v2, v3 = new_version(env, 2), new_version(env, 3)
    p2, p3 = upload(env, v2, b"v2 bytes"), upload(env, v3, b"v3 bytes")
    with env.capture(execute=False) as v2_callbacks:
        finalize_publish(v2, [p2.id])
    with env.capture(execute=True):
        finalize_publish(v3, [p3.id])
    assert master_bytes(env) == b"v3 bytes"

    for callback in v2_callbacks:  # v2's copy finally gets its turn
        callback()

    master = master_of(env)
    assert master_bytes(env) == b"v3 bytes"
    assert master.hash == _sha(b"v3 bytes")
    assert master.save_status == "copy_successful"
    assert version_of(master) == [3]


@pytest.mark.django_db
def test_stale_callback_leaves_the_newer_copys_pending_status_alone(env):
    v2, v3 = new_version(env, 2), new_version(env, 3)
    p2, p3 = upload(env, v2, b"v2 bytes"), upload(env, v3, b"v3 bytes")
    with env.capture(execute=False) as v2_callbacks:
        finalize_publish(v2, [p2.id])
    with env.capture(execute=False) as v3_callbacks:
        finalize_publish(v3, [p3.id])

    for callback in v2_callbacks:  # v3's copy has not run yet
        callback()
    master = master_of(env)
    assert master.save_status == "pending"  # not failed, not successful: v2 touched nothing
    assert not (env.root / master.path).exists()

    for callback in v3_callbacks:
        callback()
    assert master_of(env).save_status == "copy_successful"
    assert master_bytes(env) == b"v3 bytes"


@pytest.mark.django_db
def test_copy_callback_for_a_deleted_file_is_skipped(env):
    from django.utils import timezone

    with env.capture(execute=False) as callbacks:
        publish_file = upload(env, env.v1, b"v1 bytes")
        finalize_publish(env.v1, [publish_file.id])
    master = master_of(env)
    File.objects.filter(pk=master.pk).update(deleted_at=timezone.now())
    for callback in callbacks:
        callback()
    assert not (env.root / master.path).exists()
    assert File.objects.get(pk=master.pk).save_status == "pending"


@pytest.mark.django_db
def test_celery_copy_for_superseded_hash_is_skipped(env):
    from files.tasks import copy_to_production

    publish(env, env.v1, b"v1 bytes")
    master = master_of(env)
    File.objects.filter(pk=master.pk).update(save_status="pending")
    (env.root / master.path).unlink()
    copy_to_production.apply(args=(master.id, _sha(b"some older bytes")))
    assert not (env.root / master.path).exists()
    assert File.objects.get(pk=master.pk).save_status == "pending"
    copy_to_production.apply(args=(master.id, master.hash))
    assert File.objects.get(pk=master.pk).save_status == "copy_successful"


@pytest.mark.django_db
def test_naming_error_in_master_resolution_leaves_version_incomplete(env, monkeypatch):
    from naming import NamingError

    f = upload(env, env.v1, b"v1 bytes")

    def broken(*args, **kwargs):
        raise NamingError("no rule for master")

    monkeypatch.setattr("tasks.services._resolve", broken)
    with pytest.raises(NamingError):
        with env.capture(execute=True):
            finalize_publish(env.v1, [f.id])

    env.v1.refresh_from_db()
    assert env.v1.publish_status != "complete"
    assert not File.objects.filter(task=env.task, role="master").exists()
    assert env.v1.files.filter(role="master").count() == 0


@pytest.mark.django_db
def test_manual_point_master_rechecks_under_the_lock(env):
    from tasks.services import PublishNotReadyError, point_master

    publish(env, env.v1, b"v1 bytes")
    stale = Version.objects.get(pk=env.v1.pk)  # the caller saw it complete...
    assert stale.publish_status == "complete"
    Version.objects.filter(pk=stale.pk).update(publish_status="pending")  # ...then it changed
    with pytest.raises(PublishNotReadyError):
        point_master(stale, manual=True)

    Version.objects.filter(pk=stale.pk).update(publish_status="complete")
    File.objects.filter(task=env.task, role="publish").update(save_status="copy_failed")
    with pytest.raises(PublishNotReadyError):
        point_master(stale, manual=True)


@pytest.mark.django_db
def test_master_row_changing_before_the_swap_discards_the_temp_and_keeps_the_old_bytes(
    env, monkeypatch, caplog
):
    import logging

    import files.storage as st

    publish(env, env.v1, b"v1 bytes")
    master = master_of(env)
    dest_dir = (env.root / master.path).parent
    v2 = new_version(env, 2)
    p2 = upload(env, v2, b"v2 bytes")
    with env.capture(execute=False) as callbacks:
        finalize_publish(v2, [p2.id])  # master is now pending for v2's hash
    real = st.copy_to_temp

    def temp_written_then_row_moves_on(src, dest, expected_hash):
        tmp = real(src, dest, expected_hash)
        File.objects.filter(pk=master.pk).update(hash=_sha(b"a newer master"))
        return tmp

    monkeypatch.setattr(st, "copy_to_temp", temp_written_then_row_moves_on)
    with caplog.at_level(logging.INFO, logger="files.storage"):
        for callback in callbacks:
            callback()

    assert (env.root / master.path).read_bytes() == b"v1 bytes"  # destination untouched
    assert [p.name for p in dest_dir.iterdir() if p.name.endswith(".tmp")] == []
    assert File.objects.get(pk=master.pk).save_status == "pending"
    assert "superseded" in caplog.text
    env.v1.refresh_from_db()
    assert env.v1.publish_status == "complete"
