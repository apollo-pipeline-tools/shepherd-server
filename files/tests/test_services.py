import hashlib
import os
import uuid

import files.services

import pytest
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile

from files.models import File
from files.services import (
    PathConflictError,
    _write_and_hash,
    dispatch_copy,
    run_copy_inline,
    upload_file,
)
from files.storage import get_staging_path
from files.tests.factories import FileFactory
from naming import NamingError
from tasks.services import finalize_publish, generate_path, reserve_commit
from tasks.tests.scenarios import shot_version


@pytest.fixture
def env(settings, tmp_path):
    """Staging and project root under tmp_path; copy runs inline."""
    settings.FILE_STAGING_ROOT = str(tmp_path / "staging")
    settings.FILE_COPY_MODE = "inline"
    root = tmp_path / "prj"  # SERVER_STORAGE_ROOT is tmp_path (see the root conftest)
    return shot_version(root_dir="prj"), root


def _upload(version, content=b"maya bytes", name="scene.ma", role="publish", **kw):
    kw.setdefault("declared_hash", hashlib.sha256(content).hexdigest())
    user = version.person
    if role == "preview":  # previews belong to a commit, not a version
        kw.setdefault("commit", reserve_commit(version.task, user))
        version = None
    return upload_file(
        uploaded_file=SimpleUploadedFile(name, content),
        version=version,
        role=role,
        file_type_name="ma",
        user=user,
        **kw,
    )[0]


@pytest.mark.django_db
def test_upload_stores_relative_path_project_suffix_and_export_name(env):
    version, _ = env
    f = _upload(version, role="export", export_name="Camera", suffix="Diffuse")
    expected = generate_path(
        version, role="export", ext="ma", export_name="camera", suffix="diffuse"
    )
    assert f.path == expected["path"] and not os.path.isabs(f.path)
    assert f.name == expected["name"]
    assert f.project == version.task.project
    assert (f.suffix, f.export_name) == ("diffuse", "camera")
    assert f.upload_status == "uploaded" and f.type.name == "ma"
    assert f.hash == hashlib.sha256(b"maya bytes").hexdigest()


@pytest.mark.django_db
def test_upload_dedup_returns_same_row(env):
    version, _ = env
    first = _upload(version)
    again = _upload(version)
    assert again.id == first.id
    assert File.objects.count() == 1


@pytest.mark.django_db
def test_upload_same_path_different_hash_is_a_conflict(env):
    version, _ = env
    first = _upload(version, b"one")
    with pytest.raises(PathConflictError) as exc:
        _upload(version, b"two")
    assert exc.value.existing_file.id == first.id
    assert File.objects.count() == 1


@pytest.mark.django_db
def test_upload_conflict_ignores_soft_deleted_rows(env):
    version, _ = env
    _upload(version, b"one").soft_delete()
    assert _upload(version, b"two").hash == hashlib.sha256(b"two").hexdigest()


@pytest.mark.django_db
def test_upload_race_on_unique_constraint_becomes_conflict(env, monkeypatch, tmp_path):
    version, _ = env
    commit = reserve_commit(version.task, version.person)
    winner = _upload(version, b"one", role="preview", commit=commit)
    real = files.services._active_files_at
    calls = {"n": 0}

    def blind_first_time(project, path):
        calls["n"] += 1
        return File.objects.none() if calls["n"] == 1 else real(project, path)

    monkeypatch.setattr("files.services._active_files_at", blind_first_time)
    with pytest.raises(PathConflictError) as exc:
        _upload(version, b"two", role="preview", commit=commit)
    assert exc.value.existing_file.id == winner.id
    # the losing upload's staged bytes were removed; only the winner's remain
    assert len([p for p in (tmp_path / "staging").rglob("*") if p.is_file()]) == 1


@pytest.mark.django_db
def test_upload_hash_mismatch_raises_and_cleans_up_staging(env, tmp_path):
    version, _ = env
    with pytest.raises(ValidationError):
        _upload(version, declared_hash="a-hash-that-does-not-match")
    staging = tmp_path / "staging"
    assert [p for p in staging.rglob("*") if p.is_file()] == []


@pytest.mark.django_db
def test_upload_unknown_file_type_raises(env):
    version, _ = env
    with pytest.raises(ValidationError):
        upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", b"x"),
            version=version,
            role="publish",
            file_type_name="does-not-exist",
            declared_hash="h",
            user=version.person,
        )


@pytest.mark.django_db
def test_upload_extension_must_belong_to_file_type(env):
    version, _ = env
    with pytest.raises(ValidationError, match="unsupported extension 'exe'"):
        _upload(version, name="virus.exe")


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["wip", "master"])
def test_upload_rejects_master_and_wip_without_a_commit(env, role):
    version, _ = env
    with pytest.raises(ValidationError):
        _upload(version, role=role)
    assert File.objects.count() == 0


@pytest.mark.django_db
def test_upload_export_without_export_name_raises_naming_error(env):
    version, _ = env
    with pytest.raises(NamingError):
        _upload(version, role="export")


@pytest.mark.django_db
def test_inline_copy_writes_file_under_root_dir(env, django_capture_on_commit_callbacks):
    version, root = env
    with django_capture_on_commit_callbacks(execute=True):
        f = _upload(version, b"scene bytes")
    dest = root / f.path
    assert dest.read_bytes() == b"scene bytes"
    assert dest.parent.is_dir()  # nested folders were created
    assert not (root / (f.path + ".tmp")).exists()
    f.refresh_from_db()
    assert f.save_status == "copy_successful"


@pytest.mark.django_db
def test_copy_waits_for_commit(env):
    version, root = env
    f = _upload(version)  # no callbacks executed: the test transaction never commits
    assert not (root / f.path).exists()
    assert f.save_status == "pending"


@pytest.mark.django_db
def test_inline_copy_hash_mismatch_marks_failed_and_leaves_nothing(env, tmp_path):
    version, root = env
    f = FileFactory(
        project=version.task.project,
        path="film/sh010/anm/pub/v001/x.ma",
        hash="not-the-real-hash",
        save_status="pending",
    )
    staging = get_staging_path(f.storage_key)
    os.makedirs(os.path.dirname(staging))
    with open(staging, "wb") as fh:
        fh.write(b"bytes")
    run_copy_inline(f)
    f.refresh_from_db()
    assert f.save_status == "copy_failed"
    assert not (root / f.path).exists()
    assert not (root / (f.path + ".tmp")).exists()


@pytest.mark.django_db
def test_inline_copy_without_project_marks_failed(env):
    f = FileFactory(project=None, save_status="pending")
    run_copy_inline(f)
    f.refresh_from_db()
    assert f.save_status == "copy_failed"


@pytest.mark.django_db
def test_celery_mode_queues_task_on_commit(
    env, settings, monkeypatch, django_capture_on_commit_callbacks
):
    version, root = env
    settings.FILE_COPY_MODE = "celery"
    queued = []
    monkeypatch.setattr(
        "files.tasks.copy_to_production.delay", lambda *args: queued.append(args)
    )
    with django_capture_on_commit_callbacks(execute=True):
        f = _upload(version)
    assert queued == [(f.id, f.hash)]  # the hash the copy is for rides along
    assert not (root / f.path).exists()


@pytest.mark.django_db
def test_unknown_copy_mode_is_a_config_error(settings):
    settings.FILE_COPY_MODE = "carrier-pigeon"
    with pytest.raises(ImproperlyConfigured):
        dispatch_copy(FileFactory())


@pytest.mark.django_db
def test_finalize_publish_accepts_uploaded_file(env, django_capture_on_commit_callbacks):
    version, _ = env
    with django_capture_on_commit_callbacks(execute=True):
        f = _upload(version)
    result = finalize_publish(version, [f.id])
    assert result.publish_status == "complete"
    assert set(result.files.all()) == {f, File.objects.get(task=f.task, role="master")}


def test_write_and_hash_matches_separate_hash_computation(tmp_path):
    content = b"some content to hash"
    dest = tmp_path / "out.bin"
    uploaded = SimpleUploadedFile("in.bin", content)

    result_hash = _write_and_hash(uploaded, str(dest))

    assert result_hash == hashlib.sha256(content).hexdigest()
    assert dest.read_bytes() == content


def test_get_staging_path_is_deterministic_for_same_storage_key(settings, tmp_path):
    settings.FILE_STAGING_ROOT = str(tmp_path)
    key = uuid.uuid4()
    assert get_staging_path(key) == get_staging_path(key)
    assert str(tmp_path) in get_staging_path(key)
