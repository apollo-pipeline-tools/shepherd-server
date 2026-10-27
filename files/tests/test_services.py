import os
import sys
import uuid
import hashlib
from unittest import mock


import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import ValidationError

from files.services import upload_file, get_staging_path, _write_and_hash
from files.tests.factories import FileTypeFactory, FileFactory
from tasks.tests.factories import VersionFactory, TaskFactory
from productions.tests.factories import CutUnitFactory


def _fake_naming(name="scene.ma", path="/tmp/prod/scene.ma"):
    fake = mock.MagicMock()
    fake.generate_filename.return_value = name
    fake.generate_folder_path.return_value = path
    return mock.patch.dict(
        sys.modules, {"utils": mock.MagicMock(), "utils.naming": fake}
    )


@pytest.mark.django_db
def test_upload_file_stages_and_creates_record(settings, tmp_path, monkeypatch):
    monkeypatch.setattr("files.tasks.copy_to_production.delay", lambda *a, **kw: None)

    settings.FILE_STAGING_ROOT = str(tmp_path)
    prod_dir = tmp_path / "prod"
    prod_dir.mkdir()

    FileTypeFactory(name="ma")
    version = VersionFactory(task=TaskFactory(cut_unit=CutUnitFactory()))
    content = b"fake maya scene bytes"
    file_hash = hashlib.sha256(content).hexdigest()

    with _fake_naming(path=str(prod_dir / "scene.ma")):
        file_obj = upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", content),
            version=version,
            role="publish",
            file_type_name="ma",
            declared_hash=file_hash,
            user=version.person,
        )

    assert file_obj.upload_status == "uploaded"
    assert file_obj.hash == file_hash
    assert file_obj.type.name == "ma"


@pytest.mark.django_db
def test_upload_file_dedup_returns_existing_on_matching_path_and_hash(
    settings, tmp_path
):
    settings.FILE_STAGING_ROOT = str(tmp_path)
    FileTypeFactory(name="ma")
    version = VersionFactory(task=TaskFactory(cut_unit=CutUnitFactory()))
    content = b"same bytes"
    file_hash = hashlib.sha256(content).hexdigest()
    target_path = str(tmp_path / "prod" / "scene.ma")

    existing = FileFactory(
        path=target_path,
        hash=file_hash,
        upload_status="uploaded",
        project=version.task.cut_unit.project,
    )

    with _fake_naming(name="scene.ma", path=target_path):
        result = upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", content),
            version=version,
            role="publish",
            file_type_name="ma",
            declared_hash=file_hash,
            user=version.person,
        )

    assert result.id == existing.id


@pytest.mark.django_db
def test_upload_file_hash_mismatch_raises_and_cleans_up_staging(settings, tmp_path):
    settings.FILE_STAGING_ROOT = str(tmp_path)
    FileTypeFactory(name="ma")
    version = VersionFactory(task=TaskFactory(cut_unit=CutUnitFactory()))

    with _fake_naming(path=str(tmp_path / "prod" / "scene.ma")):
        with pytest.raises(ValidationError):
            upload_file(
                uploaded_file=SimpleUploadedFile("scene.ma", b"actual bytes"),
                version=version,
                role="publish",
                file_type_name="ma",
                declared_hash="a-hash-that-does-not-match",
                user=version.person,
            )

    leftover_files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert leftover_files == []  # nothing left behind in staging after the mismatch


@pytest.mark.django_db
def test_upload_file_unknown_file_type_raises():
    version = VersionFactory(task=TaskFactory(cut_unit=CutUnitFactory()))
    with pytest.raises(ValidationError):
        upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", b"bytes"),
            version=version,
            role="publish",
            file_type_name="does-not-exist",
            declared_hash="anyhash",
            user=version.person,
        )


@pytest.mark.django_db
def test_upload_file_export_role_without_export_name_raises():
    FileTypeFactory(name="ma")
    version = VersionFactory(task=TaskFactory(cut_unit=CutUnitFactory()))

    with pytest.raises(ValidationError):
        upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", b"bytes"),
            version=version,
            role="export",
            file_type_name="ma",
            declared_hash="anyhash",
            user=version.person,
            export_name=None,
        )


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
