"""Phase 3c: version-free exports (rewritten in place) and previews attachable any time."""

import hashlib
import threading
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.urls import reverse
from rest_framework import status

from files.models import File, FileType
from files.services import upload_file
from tasks.models import Version
from tasks.services import finalize_publish, reserve_commit
from tasks.tests.factories import VersionFactory
from tasks.tests.scenarios import shot_version
from users.tests.factories import ClientRoleFactory, UserFactory

EXPORT_PATH = "film/sh010/anm/pub/export/camera/prj_sh010_anm_camera.ma"


def _sha(content):
    return hashlib.sha256(content).hexdigest()


@pytest.fixture
def env(settings, tmp_path, django_capture_on_commit_callbacks):
    settings.FILE_STAGING_ROOT = str(tmp_path / "staging")
    settings.FILE_COPY_MODE = "inline"
    v1 = shot_version(root_dir=str(tmp_path / "prj"))
    for name, ext in (("abc", "abc"), ("fbx", "fbx"), ("png", "png")):
        FileType.objects.get_or_create(name=name, defaults={"extensions": [ext], "package": False})
    user = UserFactory()
    v1.task.project.team.add(user)
    return SimpleNamespace(
        task=v1.task,
        v1=v1,
        user=user,
        root=tmp_path / "prj",
        capture=django_capture_on_commit_callbacks,
    )


def new_version(env, number):
    return VersionFactory(task=env.task, version=number)


def export(env, content, *, name="camera", filename="scene.ma", file_type="ma", version=None):
    with env.capture(execute=True):
        return upload_file(
            uploaded_file=SimpleUploadedFile(filename, content),
            task=env.task,
            version=version,
            role="export",
            file_type_name=file_type,
            declared_hash=_sha(content),
            user=env.user,
            export_name=name,
        )[0]


def api_upload(client, env, content, *, filename="scene.ma", file_type="ma", **fields):
    data = {
        "file_type_name": file_type,
        "hash": _sha(content),
        "file": SimpleUploadedFile(filename, content),
        **fields,
    }
    with env.capture(execute=True):
        return client.post(reverse("file-upload"), data, format="multipart")


@pytest.fixture
def client(api_client, env):
    api_client.force_authenticate(user=env.user)
    return api_client


def on_disk(env, f):
    return (env.root / f.path).read_bytes()


def links(f):
    return sorted(f.versions.values_list("version", flat=True))


# ---------------- exports ----------------


@pytest.mark.django_db
def test_export_without_a_version_has_no_version_in_path_or_name(env):
    f = export(env, b"cam v1")
    assert f.path == EXPORT_PATH
    assert "v001" not in f.path and f.name == "prj_sh010_anm_camera.ma"
    assert f.task == env.task and f.role == "export"
    assert links(f) == []
    assert on_disk(env, f) == b"cam v1"
    assert f.save_status == "copy_successful"


@pytest.mark.django_db
def test_reexport_with_new_bytes_rewrites_the_same_row_and_returns_200(client, env):
    fields = dict(role="export", task_id=str(env.task.id), export_name="camera")
    first = api_upload(client, env, b"cam v1", **fields)
    assert first.status_code == status.HTTP_201_CREATED, first.json()
    second = api_upload(client, env, b"cam v2 longer", **fields)
    assert second.status_code == status.HTTP_200_OK, second.json()
    assert second.json()["id"] == first.json()["id"]

    f = File.objects.get(role="export", task=env.task)
    assert File.objects.filter(role="export").count() == 1
    assert on_disk(env, f) == b"cam v2 longer"
    assert f.hash == _sha(b"cam v2 longer") and f.size == len(b"cam v2 longer")
    assert f.save_status == "copy_successful"


@pytest.mark.django_db
def test_reexport_with_same_bytes_copies_nothing_and_returns_200(client, env, monkeypatch):
    fields = dict(role="export", task_id=str(env.task.id), export_name="camera")
    first = api_upload(client, env, b"same", **fields)
    import files.storage as st

    calls = []
    real = st.copy_to_temp
    monkeypatch.setattr(st, "copy_to_temp", lambda *a, **k: calls.append(a) or real(*a, **k))
    again = api_upload(client, env, b"same", **fields)
    assert again.status_code == status.HTTP_200_OK
    assert again.json()["id"] == first.json()["id"]
    assert calls == []


@pytest.mark.django_db
def test_same_export_name_with_different_extensions_makes_two_rows(env):
    a = export(env, b"abc bytes", filename="cam.abc", file_type="abc")
    b = export(env, b"fbx bytes", filename="cam.fbx", file_type="fbx")
    assert a.id != b.id
    assert a.path.endswith("camera.abc") and b.path.endswith("camera.fbx")
    assert File.objects.filter(role="export", task=env.task).count() == 2


@pytest.mark.django_db
def test_export_with_a_version_links_only_that_version_and_relink_moves_it(env):
    v2 = new_version(env, 2)
    f = export(env, b"cam v1", version=env.v1)
    assert links(f) == [1]
    again = export(env, b"cam v2", version=v2)
    assert again.id == f.id
    assert links(again) == [2]
    assert env.v1.files.filter(role="export").count() == 0
    # an identical re-export naming a newer version moves the link too
    v3 = new_version(env, 3)
    same = export(env, b"cam v2", version=v3)
    assert same.id == f.id and links(same) == [3]


@pytest.mark.django_db
def test_export_without_a_version_leaves_existing_links_alone(env):
    f = export(env, b"cam v1", version=env.v1)
    export(env, b"cam v2")
    assert links(f) == [1]


@pytest.mark.django_db
def test_export_with_a_version_of_another_task_is_404(client, env):
    other = VersionFactory(task=shot_version(project_code="other").task)
    env.task.project.team.add(env.user)
    response = api_upload(
        client, env, b"x", role="export", task_id=str(env.task.id),
        version_id=str(other.id), export_name="camera",
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert File.objects.filter(role="export").count() == 0


@pytest.mark.django_db
def test_export_needs_task_id_and_export_name(client, env):
    no_task = api_upload(client, env, b"x", role="export", export_name="camera")
    assert no_task.status_code == status.HTTP_400_BAD_REQUEST
    no_name = api_upload(client, env, b"x", role="export", task_id=str(env.task.id))
    assert no_name.status_code == status.HTTP_400_BAD_REQUEST
    assert no_name.json()["code"] == "naming_error"


@pytest.mark.django_db
def test_generate_path_for_an_export_needs_no_version(client, env):
    response = client.post(
        reverse("task-generate-path-action", args=[env.task.id]),
        {"role": "export", "file_type": "ma", "export_name": "camera"},
    )
    assert response.status_code == 200, response.json()
    assert response.json()["path"] == EXPORT_PATH
    # every other role still needs one
    publish = client.post(
        reverse("task-generate-path-action", args=[env.task.id]), {"role": "publish", "file_type": "ma"}
    )
    assert publish.status_code == 404


@pytest.mark.django_db
def test_in_place_export_update_ignores_a_late_copy_of_the_old_bytes(env):
    first = export(env, b"cam v1")
    with env.capture(execute=False) as old_callbacks:
        # reuse the first copy's callback shape: queue a copy for the v1 content
        from files.services import dispatch_copy

        File.objects.filter(pk=first.pk).update(save_status="pending")
        first.refresh_from_db()
        dispatch_copy(first)
    export(env, b"cam v2 is newer")
    for callback in old_callbacks:  # the v1 copy finally runs
        callback()
    f = File.objects.get(pk=first.pk)
    assert on_disk(env, f) == b"cam v2 is newer"
    assert f.hash == _sha(b"cam v2 is newer") and f.save_status == "copy_successful"


@pytest.mark.django_db(transaction=True)
def test_concurrent_reexport_leaves_one_row_matching_the_bytes_on_disk(env):
    first = export(env, b"cam v1")
    contents = {1: b"first contender bytes", 2: b"second contender, a little longer"}
    barrier = threading.Barrier(2)
    errors = []

    def worker(i):
        try:
            barrier.wait()
            upload_file(
                uploaded_file=SimpleUploadedFile("scene.ma", contents[i]),
                task=env.task,
                role="export",
                file_type_name="ma",
                declared_hash=_sha(contents[i]),
                user=env.user,
                export_name="camera",
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in contents]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    rows = File.objects.filter(role="export", task=env.task)
    assert rows.count() == 1
    f = rows.get()
    assert f.id == first.id
    disk = on_disk(env, f)
    assert disk in contents.values()
    assert f.hash == _sha(disk)  # the row describes exactly what is on disk
    assert f.save_status == "copy_successful"
    leftovers = [p.name for p in (env.root / f.path).parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


# ---------------- previews ----------------


def publish_v1(env, content=b"scene"):
    """Upload v1's publish file and finalize it (the copy must land before finalize)."""
    with env.capture(execute=True):
        pub = upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", content),
            version=env.v1, role="publish", file_type_name="ma",
            declared_hash=_sha(content), user=env.user,
        )[0]
    with env.capture(execute=True):
        finalize_publish(env.v1, [pub.id])
    return pub


def preview(env, commit, content, suffix="a"):
    with env.capture(execute=True):
        return upload_file(
            uploaded_file=SimpleUploadedFile("frame.png", content),
            commit=commit,
            role="preview",
            file_type_name="png",
            declared_hash=_sha(content),
            user=env.user,
            suffix=suffix,
        )[0]


def new_commit(env, task=None):
    return reserve_commit(task or env.task, env.user)


@pytest.mark.django_db
def test_preview_uploaded_after_finalize_leaves_the_version_complete(env):
    pub = publish_v1(env)
    prv = preview(env, new_commit(env), b"png bytes")
    env.v1.refresh_from_db()
    assert env.v1.publish_status == "complete"
    assert prv.task == env.task and links(prv) == []  # on its commit, not on the version
    assert on_disk(env, prv) == b"png bytes"
    # a retried finalize is still a no-op
    assert finalize_publish(env.v1, [pub.id]) == env.v1


@pytest.mark.django_db
def test_finalize_ignores_an_unready_export_or_preview(env):
    commit = new_commit(env)
    export(env, b"cam", version=env.v1)
    File.objects.filter(role="export").update(save_status="pending")
    prv = preview(env, commit, b"frame")
    File.objects.filter(pk=prv.pk).update(save_status="copy_failed")
    pub = publish_v1(env)
    assert Version.objects.get(pk=env.v1.pk).publish_status == "complete"


@pytest.mark.django_db
def test_preview_path_conflict_is_409(client, env):
    commit = new_commit(env)

    def post(content):
        return api_upload(
            client, env, content, filename="frame.png", file_type="png",
            role="preview", commit_id=str(commit.id), suffix="a",
        )

    assert post(b"one").status_code == 201
    conflict = post(b"two")
    assert conflict.status_code == status.HTTP_409_CONFLICT
    assert conflict.json()["code"] == "path_conflict"
    assert post(b"one").status_code == 200  # identical bytes: dedup, nothing created


@pytest.mark.django_db
def test_preview_requires_a_commit_and_refuses_a_version(client, env):
    no_commit = api_upload(
        client, env, b"x", filename="frame.png", file_type="png",
        role="preview", task_id=str(env.task.id),
    )
    assert no_commit.status_code == status.HTTP_400_BAD_REQUEST
    with_version = api_upload(
        client, env, b"x", filename="frame.png", file_type="png",
        role="preview", version_id=str(env.v1.id),
    )
    assert with_version.status_code == status.HTTP_400_BAD_REQUEST
    assert File.objects.filter(role="preview").count() == 0


# ---------------- visibility ----------------


@pytest.mark.django_db
def test_clients_cannot_see_exports_or_previews(api_client, env):
    exp = export(env, b"cam")
    prv = preview(env, new_commit(env), b"frame")
    env.task.status.is_client_allowed = True  # the task is visible; only the role hides them
    env.task.status.save()
    client_user = UserFactory(role=ClientRoleFactory())
    env.task.project.clients.add(client_user)
    api_client.force_authenticate(user=client_user)
    ids = {f["id"] for f in api_client.get(reverse("file-list")).json()["results"]}
    assert str(exp.id) not in ids and str(prv.id) not in ids
    for f in (exp, prv):
        assert api_client.get(reverse("file-detail", args=[f.id])).status_code == 404


def _queue_export_update(env, content):
    """Re-export `content`, but only queue the copy; returns its callbacks."""
    with env.capture(execute=False) as callbacks:
        upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", content),
            task=env.task, role="export", file_type_name="ma",
            declared_hash=_sha(content), user=env.user, export_name="camera",
        )
    return callbacks


def _leftover_temps(env, f):
    return [p.name for p in (env.root / f.path).parent.iterdir() if p.name.endswith(".tmp")]


@pytest.mark.django_db
def test_row_changing_between_temp_and_swap_discards_the_temp(env, monkeypatch, caplog):
    import logging

    import files.storage as st

    first = export(env, b"cam v1")
    callbacks = _queue_export_update(env, b"cam v2")
    real = st.copy_to_temp

    def temp_written_then_row_moves_on(src, dest, expected_hash):
        tmp = real(src, dest, expected_hash)
        File.objects.filter(pk=first.pk).update(hash=_sha(b"cam v3"))
        return tmp

    monkeypatch.setattr(st, "copy_to_temp", temp_written_then_row_moves_on)
    with caplog.at_level(logging.INFO, logger="files.storage"):
        for callback in callbacks:
            callback()

    f = File.objects.get(pk=first.pk)
    assert on_disk(env, f) == b"cam v1"  # destination untouched
    assert _leftover_temps(env, f) == []
    assert f.save_status == "pending"  # not overwritten by the stale copy
    assert "superseded" in caplog.text


@pytest.mark.django_db
def test_a_failed_copy_does_not_mark_failed_when_the_row_moved_on(env, monkeypatch):
    import files.storage as st
    from files.storage import CopyError

    first = export(env, b"cam v1")
    callbacks = _queue_export_update(env, b"cam v2")

    def row_moves_on_then_copy_fails(src, dest, expected_hash):
        File.objects.filter(pk=first.pk).update(hash=_sha(b"cam v3"))
        raise CopyError(f"disk full writing {dest}")

    monkeypatch.setattr(st, "copy_to_temp", row_moves_on_then_copy_fails)
    for callback in callbacks:
        callback()
    assert File.objects.get(pk=first.pk).save_status == "pending"


@pytest.mark.django_db
def test_a_failed_copy_marks_failed_when_the_row_still_matches(env, monkeypatch):
    import files.storage as st
    from files.storage import CopyError

    first = export(env, b"cam v1")
    callbacks = _queue_export_update(env, b"cam v2")

    def fails(src, dest, expected_hash):
        raise CopyError(f"disk full writing {dest}")

    monkeypatch.setattr(st, "copy_to_temp", fails)
    for callback in callbacks:
        callback()
    f = File.objects.get(pk=first.pk)
    assert f.save_status == "copy_failed"
    assert on_disk(env, f) == b"cam v1"


@pytest.mark.django_db(transaction=True)
def test_no_transaction_is_open_while_the_bytes_are_copied(env, monkeypatch):
    import files.storage as st
    from files.tasks import copy_to_production

    seen = {}
    real_copy, real_swap = st.copy_to_temp, st.swap_into_place

    def copy(*args):
        seen.setdefault("copy", []).append(connection.in_atomic_block)
        return real_copy(*args)

    def swap(*args):
        seen.setdefault("swap", []).append(connection.in_atomic_block)
        return real_swap(*args)

    monkeypatch.setattr(st, "copy_to_temp", copy)
    monkeypatch.setattr(st, "swap_into_place", swap)

    f = export(env, b"cam v1")  # inline copy
    export(env, b"cam v2")  # in-place update, inline copy
    File.objects.filter(pk=f.pk).update(save_status="pending")
    copy_to_production.apply(args=(f.id, File.objects.get(pk=f.pk).hash))  # celery path

    assert seen["copy"] == [False, False, False]  # the slow part: no transaction
    assert seen["swap"] == [True, True, True]  # only the short swap-and-record is in one
