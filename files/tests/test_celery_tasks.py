import os
import uuid
import hashlib

import pytest

from files.tasks import copy_to_production
from files.tests.factories import FileFactory


@pytest.mark.django_db
def test_copy_to_production_success_sets_save_status(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    production_dir = tmp_path / "production"
    production_dir.mkdir()

    content = b"scene bytes"
    file_hash = hashlib.sha256(content).hexdigest()

    file_obj = FileFactory(
        path=str(production_dir / "scene.ma"),
        hash=file_hash,
        upload_status="uploaded",
        save_status="pending",
    )
    staging_path = staging_dir / str(file_obj.storage_key)
    staging_path.write_bytes(content)
    monkeypatch.setattr("files.tasks.get_staging_path", lambda key: str(staging_path))

    copy_to_production.apply(args=(file_obj.id,))

    file_obj.refresh_from_db()
    assert file_obj.save_status == "copy_successful"
    assert os.path.exists(file_obj.path)
    assert open(file_obj.path, "rb").read() == content


@pytest.mark.django_db
def test_copy_to_production_already_successful_is_noop(monkeypatch):
    file_obj = FileFactory(save_status="copy_successful")
    called = {"n": 0}

    def tripwire(key):
        called["n"] += 1
        return "/should/never/be/used"

    monkeypatch.setattr("files.tasks.get_staging_path", tripwire)

    copy_to_production.apply(args=(file_obj.id,))

    assert called["n"] == 0  # returned before ever looking up the staging path


@pytest.mark.django_db
def test_copy_to_production_missing_file_record_does_not_retry():
    result = copy_to_production.apply(args=(uuid.uuid4(),))
    assert result.successful()  # returns quietly, no exception -- nothing to do


@pytest.mark.django_db
def test_copy_to_production_hash_mismatch_retries(tmp_path, monkeypatch):
    """
    Confirms a failed attempt doesn't give up immediately: the first copy
    produces corrupt bytes, the second succeeds, and shutil.copy2 is
    confirmed to have been called more than once.
    """
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    production_dir = tmp_path / "production"
    production_dir.mkdir()

    good_content = b"correct bytes"
    file_hash = hashlib.sha256(good_content).hexdigest()

    file_obj = FileFactory(
        path=str(production_dir / "scene.ma"), hash=file_hash, save_status="pending"
    )
    staging_path = staging_dir / str(file_obj.storage_key)
    staging_path.write_bytes(good_content)
    monkeypatch.setattr("files.tasks.get_staging_path", lambda key: str(staging_path))

    call_count = {"n": 0}
    import shutil

    original_copy2 = shutil.copy2

    def flaky_copy2(src, dst):
        call_count["n"] += 1
        if call_count["n"] == 1:
            with open(dst, "wb") as f:
                f.write(b"corrupted on first attempt")
        else:
            original_copy2(src, dst)

    monkeypatch.setattr("files.tasks.shutil.copy2", flaky_copy2)

    copy_to_production.apply(args=(file_obj.id,))

    file_obj.refresh_from_db()
    assert call_count["n"] >= 2
    assert file_obj.save_status == "copy_successful"


@pytest.mark.django_db
def test_copy_to_production_exhausted_retries_sets_copy_failed(tmp_path, monkeypatch):
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    production_dir = tmp_path / "production"
    production_dir.mkdir()

    file_obj = FileFactory(
        path=str(production_dir / "scene.ma"),
        hash="this-will-never-match",
        save_status="pending",
    )
    staging_path = staging_dir / str(file_obj.storage_key)
    staging_path.write_bytes(b"always different bytes")

    monkeypatch.setattr("files.tasks.get_staging_path", lambda key: str(staging_path))
    monkeypatch.setattr(copy_to_production, "max_retries", 1)  # keep the test fast

    copy_to_production.apply(args=(file_obj.id,))

    file_obj.refresh_from_db()
    assert file_obj.save_status == "copy_failed"


@pytest.mark.django_db
def test_copy_to_production_uses_atomic_rename_not_partial_write(tmp_path, monkeypatch):
    """Confirms a failed copy never leaves a partial file at the real
    production path -- at most a .tmp file, cleaned up on failure."""
    staging_dir = tmp_path / "staging"
    staging_dir.mkdir()
    production_dir = tmp_path / "production"
    production_dir.mkdir()

    file_obj = FileFactory(
        path=str(production_dir / "scene.ma"),
        hash="mismatched-hash",
        save_status="pending",
    )
    staging_path = staging_dir / str(file_obj.storage_key)
    staging_path.write_bytes(b"some bytes")
    monkeypatch.setattr("files.tasks.get_staging_path", lambda key: str(staging_path))
    monkeypatch.setattr(copy_to_production, "max_retries", 0)

    copy_to_production.apply(args=(file_obj.id,))

    assert not os.path.exists(file_obj.path)
    assert not os.path.exists(file_obj.path + ".tmp")
