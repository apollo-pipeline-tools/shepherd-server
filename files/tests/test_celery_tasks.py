import os
import hashlib
import uuid

import pytest

from files.tasks import copy_to_production
from files.tests.factories import FileFactory
from productions.tests.factories import ProjectFactory


def _staged(tmp_path, monkeypatch, content=b"scene bytes", hash_=None, rel="a/b/scene.ma"):
    """A pending file whose staged bytes exist and whose project root is tmp_path/prod."""
    project = ProjectFactory(root_dir=str(tmp_path / "prod"))
    file_obj = FileFactory(
        project=project,
        path=rel,
        hash=hash_ or hashlib.sha256(content).hexdigest(),
        upload_status="uploaded",
        save_status="pending",
    )
    staging_path = tmp_path / "staging" / str(file_obj.storage_key)
    staging_path.parent.mkdir(exist_ok=True)
    staging_path.write_bytes(content)
    monkeypatch.setattr("files.storage.get_staging_path", lambda key: str(staging_path))
    return file_obj, tmp_path / "prod" / rel


@pytest.mark.django_db
def test_copy_to_production_success_sets_save_status(tmp_path, monkeypatch):
    file_obj, dest = _staged(tmp_path, monkeypatch)

    copy_to_production.apply(args=(file_obj.id,))

    file_obj.refresh_from_db()
    assert file_obj.save_status == "copy_successful"
    assert dest.read_bytes() == b"scene bytes"


@pytest.mark.django_db
def test_copy_to_production_already_successful_is_noop(monkeypatch):
    file_obj = FileFactory(save_status="copy_successful")
    called = {"n": 0}

    def tripwire(key):
        called["n"] += 1
        return "/should/never/be/used"

    monkeypatch.setattr("files.storage.get_staging_path", tripwire)

    copy_to_production.apply(args=(file_obj.id,))

    assert called["n"] == 0  # returned before ever looking up the staging path


@pytest.mark.django_db
def test_copy_to_production_missing_file_record_does_not_retry():
    result = copy_to_production.apply(args=(uuid.uuid4(),))
    assert result.successful()  # returns quietly, no exception -- nothing to do


@pytest.mark.django_db
def test_copy_to_production_failed_attempt_is_retried(tmp_path, monkeypatch):
    """The first copy produces corrupt bytes, the second succeeds."""
    file_obj, dest = _staged(tmp_path, monkeypatch, content=b"correct bytes")

    import shutil

    original_copy2 = shutil.copy2
    calls = {"n": 0}

    def flaky_copy2(src, dst):
        calls["n"] += 1
        if calls["n"] == 1:
            with open(dst, "wb") as f:
                f.write(b"corrupted on first attempt")
        else:
            original_copy2(src, dst)

    monkeypatch.setattr("files.storage.shutil.copy2", flaky_copy2)

    copy_to_production.apply(args=(file_obj.id,))

    file_obj.refresh_from_db()
    assert calls["n"] >= 2
    assert file_obj.save_status == "copy_successful"
    assert dest.read_bytes() == b"correct bytes"


@pytest.mark.django_db
def test_copy_to_production_exhausted_retries_sets_copy_failed(tmp_path, monkeypatch):
    file_obj, dest = _staged(tmp_path, monkeypatch, hash_="this-will-never-match")
    monkeypatch.setattr(copy_to_production, "max_retries", 1)  # keep the test fast

    copy_to_production.apply(args=(file_obj.id,))

    file_obj.refresh_from_db()
    assert file_obj.save_status == "copy_failed"
    assert not dest.exists()
    assert not os.path.exists(str(dest) + ".tmp")


@pytest.mark.django_db
def test_copy_to_production_file_without_project_fails_without_retry(monkeypatch):
    file_obj = FileFactory(project=None, save_status="pending")
    monkeypatch.setattr("files.storage.get_staging_path", lambda key: "/nope")

    result = copy_to_production.apply(args=(file_obj.id,))

    file_obj.refresh_from_db()
    assert result.successful()
    assert file_obj.save_status == "copy_failed"
