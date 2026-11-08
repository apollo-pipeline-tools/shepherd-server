import os
import time
import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.conf import settings as dj_settings
from django.urls import reverse
from rest_framework import status

from files.models import File
from files.storage import get_staging_path
from files.tests.factories import FileFactory
from files.tests.test_bundles import FIRST, _folder, _listing, _read, _sha
from productions.tests.factories import ProjectFactory
from tasks.tests.scenarios import shot_version
from users.tests.factories import UserFactory


@pytest.fixture
def env(api_client, settings, tmp_path):
    settings.FILE_COPY_MODE = "inline"
    settings.FILE_STAGING_ROOT = str(tmp_path / "blobs")  # not on the project share's path
    version = shot_version(root_dir="prj")
    user = UserFactory(site="remote")
    version.task.project.team.add(user)
    api_client.force_authenticate(user=user)
    return version


def _stage(api_client, content, declared=None):
    return api_client.post(
        reverse("file-staging"),
        {"file": SimpleUploadedFile("x.bin", content), "hash": declared or _sha(content)},
        format="multipart",
    )


def _stage_all(api_client, members):
    keys = {}
    for name, content in members.items():
        response = _stage(api_client, content)
        assert response.status_code == status.HTTP_201_CREATED, response.json()
        keys[name] = response.json()["staging_key"]
    return keys


def _post_bundle(api_client, env, members, **extra):
    body = {
        "task_id": str(env.task.id), "role": "export", "kind": "bundle",
        "export_name": "rig", "file_type_name": "ma",
        "manifest": [{"name": n, "size": len(c), "hash": _sha(c)} for n, c in members.items()],
        **extra,
    }
    return api_client.post(reverse("file-register"), body)


# --- POST /files/staging/ ---------------------------------------------------------


@pytest.mark.django_db
def test_staging_upload_writes_the_blob_and_makes_no_row(api_client, env):
    response = _stage(api_client, b"some bytes")
    assert response.status_code == status.HTTP_201_CREATED
    body = response.json()
    assert (body["size"], body["hash"]) == (10, _sha(b"some bytes"))
    assert open(get_staging_path(body["staging_key"]), "rb").read() == b"some bytes"
    assert File.objects.count() == 0


@pytest.mark.django_db
def test_staging_upload_with_a_wrong_hash_is_409_and_leaves_nothing(api_client, env, tmp_path):
    response = _stage(api_client, b"some bytes", declared=_sha(b"other"))
    assert response.status_code == status.HTTP_409_CONFLICT
    assert (response.json()["code"], response.json()["reason"]) == ("verification_failed", "hash")
    assert [p for p in (tmp_path / "blobs").rglob("*") if p.is_file()] == []


@pytest.mark.django_db
def test_staging_upload_needs_a_file_and_a_hash(api_client, env):
    assert api_client.post(reverse("file-staging"), {}, format="multipart").status_code == 400
    no_hash = api_client.post(
        reverse("file-staging"), {"file": SimpleUploadedFile("x", b"y")}, format="multipart"
    )
    assert no_hash.status_code == status.HTTP_400_BAD_REQUEST


# --- register with staging_keys ---------------------------------------------------


@pytest.mark.django_db
def test_remote_user_registers_a_bundle_from_staged_blobs(api_client, env):
    keys = _stage_all(api_client, FIRST)
    response = _post_bundle(api_client, env, FIRST, staging_keys=keys)
    assert response.status_code == status.HTTP_201_CREATED, response.json()
    assert _listing(env) == ["a.ma", "b.ma", "c.mb"]  # no copied temp files left
    assert _read(env, "b.ma") == b"bravo"
    assert not any(os.path.exists(get_staging_path(k)) for k in keys.values())  # blobs spent
    f = File.objects.get(pk=response.json()["id"])
    assert f.kind == "bundle" and [m["name"] for m in f.manifest] == ["a.ma", "b.ma", "c.mb"]


@pytest.mark.django_db
def test_staged_update_copies_only_what_changed(api_client, env):
    first = _post_bundle(api_client, env, FIRST, staging_keys=_stage_all(api_client, FIRST))
    second = {"a.ma": b"alpha", "b.ma": b"bravo v2"}  # a unchanged, c removed
    keys = _stage_all(api_client, {"b.ma": b"bravo v2"})
    response = _post_bundle(api_client, env, second, staging_keys=keys)
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["id"] == first.json()["id"]
    assert _listing(env) == ["a.ma", "b.ma"] and _read(env, "b.ma") == b"bravo v2"


@pytest.mark.django_db
def test_remote_user_cannot_use_tmp_names(api_client, env):
    response = _post_bundle(api_client, env, FIRST, tmp_names={})
    assert response.status_code == status.HTTP_403_FORBIDDEN
    both = _post_bundle(api_client, env, FIRST, tmp_names={}, staging_keys={})
    assert both.status_code == status.HTTP_403_FORBIDDEN
    assert File.objects.count() == 0


@pytest.mark.django_db
def test_remote_user_still_cannot_register_a_single_file(api_client, env):
    response = api_client.post(reverse("file-register"), {
        "version_id": str(env.id), "role": "publish", "file_type_name": "ma",
    })
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
@pytest.mark.parametrize("given", ["both", "neither"])
def test_exactly_one_of_staging_keys_and_tmp_names(api_client, env, settings, given):
    studio = UserFactory()  # a studio user may send either, so the 400 is not the 403
    env.task.project.team.add(studio)
    api_client.force_authenticate(user=studio)
    extra = {"tmp_names": {}, "staging_keys": {}} if given == "both" else {}
    response = _post_bundle(api_client, env, FIRST, **extra)
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert File.objects.count() == 0


@pytest.mark.django_db
def test_remote_user_giving_neither_is_refused_first(api_client, env):
    # neither given by a remote user: refused before anything else (403, not 400)
    assert _post_bundle(api_client, env, FIRST).status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_blob_with_the_wrong_hash_is_409_with_the_member(api_client, env):
    keys = _stage_all(api_client, FIRST)
    # b.ma's blob is replaced by other bytes of the same size
    with open(get_staging_path(keys["b.ma"]), "wb") as fh:
        fh.write(b"BRAVO")
    response = _post_bundle(api_client, env, FIRST, staging_keys=keys)
    assert response.status_code == status.HTTP_409_CONFLICT
    body = response.json()
    assert (body["code"], body["reason"], body["member"]) == ("verification_failed", "hash", "b.ma")
    assert _listing(env) == [] and File.objects.count() == 0  # nothing applied, no stray temp
    assert os.path.exists(get_staging_path(keys["a.ma"]))  # blobs kept for a retry


@pytest.mark.django_db
def test_blob_with_the_wrong_size_is_409(api_client, env):
    keys = _stage_all(api_client, FIRST)
    with open(get_staging_path(keys["a.ma"]), "wb") as fh:
        fh.write(b"much longer than alpha")
    response = _post_bundle(api_client, env, FIRST, staging_keys=keys)
    assert response.status_code == status.HTTP_409_CONFLICT
    assert (response.json()["reason"], response.json()["member"]) == ("size", "a.ma")


@pytest.mark.django_db
def test_missing_blob_is_409_missing(api_client, env):
    keys = _stage_all(api_client, FIRST)
    os.remove(get_staging_path(keys["c.mb"]))
    response = _post_bundle(api_client, env, FIRST, staging_keys=keys)
    assert response.status_code == status.HTTP_409_CONFLICT
    assert (response.json()["reason"], response.json()["member"]) == ("missing", "c.mb")
    assert _listing(env) == []


@pytest.mark.django_db
def test_member_with_no_blob_is_missing(api_client, env):
    keys = _stage_all(api_client, {"a.ma": b"alpha", "b.ma": b"bravo"})
    response = _post_bundle(api_client, env, FIRST, staging_keys=keys)  # c.mb has none
    assert response.status_code == status.HTTP_409_CONFLICT
    assert (response.json()["reason"], response.json()["member"]) == ("missing", "c.mb")


@pytest.mark.django_db
def test_bad_staging_keys_are_400(api_client, env):
    for keys in ({"a.ma": "not-a-uuid"}, {"zzz.ma": str(uuid.uuid4())}, ["a"]):
        response = _post_bundle(api_client, env, FIRST, staging_keys=keys)
        assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_failed_apply_keeps_the_blobs_for_a_retry(api_client, env, monkeypatch):
    keys = _stage_all(api_client, FIRST)
    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk went away")
        return real(src, dst)

    monkeypatch.setattr("files.bundles.os.replace", flaky)
    response = _post_bundle(api_client, env, FIRST, staging_keys=keys)
    assert response.json()["code"] == "apply_failed"
    assert all(os.path.exists(get_staging_path(k)) for k in keys.values())
    assert _listing(env) == ["a.ma"]  # the copied temp files are gone
    monkeypatch.undo()
    retry = _post_bundle(api_client, env, FIRST, staging_keys=keys)
    assert retry.status_code == status.HTTP_200_OK
    assert _listing(env) == ["a.ma", "b.ma", "c.mb"]


# --- probe fallback ---------------------------------------------------------------


@pytest.mark.django_db
def test_probe_falls_back_to_replace_when_hard_links_fail(api_client, env, monkeypatch):
    def no_links(*args, **kwargs):
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr("files.storage.os.link", no_links)
    first = api_client.get(reverse("storage-list"), {"platform": "linux"})
    assert first.status_code == status.HTTP_200_OK, first.json()
    token = first.json()["token"]
    again = api_client.get(reverse("storage-list"), {"platform": "linux"})
    assert again.json()["token"] == token
    assert os.listdir(dj_settings.SERVER_STORAGE_ROOT) == [".shepherd_probe"]  # no temp left


# --- manage.py prune_staging ------------------------------------------------------

HOUR = 3600


def _age(path, hours):
    old = time.time() - hours * HOUR
    os.utime(path, (old, old))


def _write(path, content=b"x", hours=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(content)
    _age(path, hours)
    return path


@pytest.fixture
def litter(settings, tmp_path):
    """Old and new leftovers in all three places, plus things prune must never touch."""
    settings.FILE_STAGING_ROOT = str(tmp_path / "blobs")
    root = dj_settings.SERVER_STORAGE_ROOT
    project = ProjectFactory(root_dir="prj")
    pending = FileFactory(project=project, save_status="pending", path="a/pending.ma")
    done = FileFactory(project=project, save_status="copy_successful", path="a/done.ma")
    hexid = uuid.uuid4().hex
    paths = {
        # a) FILE_STAGING_ROOT
        "old_blob": _write(get_staging_path(uuid.uuid4()), b"12345", hours=30),
        "new_blob": _write(get_staging_path(uuid.uuid4()), hours=1),
        "pending_blob": _write(get_staging_path(pending.storage_key), hours=30),
        "done_blob": _write(get_staging_path(done.storage_key), b"123", hours=30),
        "foreign_in_blobs": _write(os.path.join(str(tmp_path / "blobs"), "notes.txt"), hours=30),
        # b) SERVER_STORAGE_ROOT/_staging
        "old_staged": _write(os.path.join(root, "_staging", f"x.ma.{hexid}.tmp"), b"123456", hours=30),
        "new_staged": _write(os.path.join(root, "_staging", f"y.ma.{uuid.uuid4().hex}.tmp"), hours=1),
        # c) tmp leftovers under project roots
        "old_tmp": _write(os.path.join(root, "prj", "film", f"s.ma.{hexid}.tmp"), b"1234567", hours=30),
        "new_tmp": _write(os.path.join(root, "prj", "film", f"t.ma.{uuid.uuid4().hex}.tmp"), hours=1),
        "real_file": _write(os.path.join(root, "prj", "film", "s.ma"), hours=30),
        "short_hex": _write(os.path.join(root, "prj", "film", "s.ma.abc123.tmp"), hours=30),
        "outside_projects": _write(os.path.join(root, "elsewhere", f"z.ma.{hexid}.tmp"), hours=30),
        "probe": _write(os.path.join(root, ".shepherd_probe"), hours=30),
    }
    return paths


GONE = ["old_blob", "done_blob", "old_staged", "old_tmp"]
KEPT = [
    "new_blob", "pending_blob", "foreign_in_blobs", "new_staged", "new_tmp",
    "real_file", "short_hex", "outside_projects", "probe",
]


@pytest.mark.django_db
def test_prune_staging_deletes_old_leftovers_only(litter, capsys):
    call_command("prune_staging")
    out = capsys.readouterr().out
    for name in GONE:
        assert not os.path.exists(litter[name]), name
    for name in KEPT:
        assert os.path.exists(litter[name]), name
    assert "Deleted 2 staging blob(s), 8 bytes." in out
    assert "Deleted 1 _staging file(s), 6 bytes." in out
    assert "Deleted 1 temp file(s), 7 bytes." in out


@pytest.mark.django_db
def test_prune_staging_dry_run_deletes_nothing(litter, capsys):
    call_command("prune_staging", "--dry-run")
    out = capsys.readouterr().out
    assert all(os.path.exists(p) for p in litter.values())
    assert "Would delete 2 staging blob(s), 8 bytes." in out
    assert "would delete: temp file" in out


@pytest.mark.django_db
def test_prune_staging_hours_option(litter):
    call_command("prune_staging", "--hours", "0.5")  # now the "new" ones are old too
    assert not os.path.exists(litter["new_blob"]) and not os.path.exists(litter["new_tmp"])
    assert not os.path.exists(litter["new_staged"])
    assert os.path.exists(litter["pending_blob"]) and os.path.exists(litter["real_file"])
    assert os.path.exists(litter["short_hex"]) and os.path.exists(litter["probe"])
