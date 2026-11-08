import hashlib
import os
import stat
import uuid

import pytest
from django.conf import settings as dj_settings
from django.urls import reverse
from rest_framework import status

from files.bundles import bundle_hash
from files.models import File
from tasks.services import generate_path
from tasks.tests.scenarios import shot_version
from users.tests.factories import UserFactory


@pytest.fixture
def env(api_client, settings):
    settings.FILE_COPY_MODE = "inline"
    version = shot_version(root_dir="prj")
    user = UserFactory()
    version.task.project.team.add(user)
    api_client.force_authenticate(user=user)
    return version


def _sha(content):
    return hashlib.sha256(content).hexdigest()


def _folder(env, export_name="rig"):
    info = generate_path(None, role="export", ext="ma", export_name=export_name, task=env.task)
    return os.path.join(dj_settings.SERVER_STORAGE_ROOT, "prj", info["directory"])


def _register(api_client, env, members, *, tmp_for=None, export_name="rig", **extra):
    """members: {name: bytes}. Writes a temp file in the bundle folder for each name in
    tmp_for (default: all) and posts the register call. Returns (response, tmp_paths)."""
    folder = _folder(env, export_name)
    os.makedirs(folder, exist_ok=True)
    tmp_for = list(members) if tmp_for is None else tmp_for
    tmp_names, tmp_paths = {}, []
    for name in tmp_for:
        tmp_name = f"{name.lower()}.{uuid.uuid4().hex}.tmp"  # tmp names use the lowercased member
        path = os.path.join(folder, tmp_name)
        with open(path, "wb") as fh:
            fh.write(members[name])
        tmp_names[name] = tmp_name
        tmp_paths.append(path)
    body = {
        "task_id": str(env.task.id),
        "role": "export",
        "kind": "bundle",
        "export_name": export_name,
        "file_type_name": "ma",
        "manifest": [
            {"name": n, "size": len(c), "hash": _sha(c)} for n, c in members.items()
        ],
        "tmp_names": tmp_names,
        **extra,
    }
    return api_client.post(reverse("file-register"), body), tmp_paths


def _read(env, name):
    with open(os.path.join(_folder(env), name), "rb") as fh:
        return fh.read()


def _listing(env):
    return sorted(os.listdir(_folder(env)))


def _single_name(env):
    return generate_path(None, role="export", ext="ma", export_name="rig", task=env.task)["name"]


FIRST = {"a.ma": b"alpha", "b.ma": b"bravo", "c.mb": b"charlie"}


@pytest.mark.django_db
def test_new_bundle_of_three_members(api_client, env):
    response, tmps = _register(api_client, env, FIRST)
    assert response.status_code == status.HTTP_201_CREATED, response.json()
    assert _listing(env) == ["a.ma", "b.ma", "c.mb"]  # temp files are gone
    assert not any(os.path.exists(t) for t in tmps)
    for name, content in FIRST.items():
        assert _read(env, name) == content
        mode = os.stat(os.path.join(_folder(env), name)).st_mode
        assert mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH) == 0
    f = File.objects.get(pk=response.data["id"])
    manifest = [{"name": n, "size": len(c), "hash": _sha(c)} for n, c in FIRST.items()]
    assert (f.kind, f.role, f.upload_status, f.save_status) == (
        "bundle", "export", "uploaded", "copy_successful"
    )
    assert f.manifest == manifest
    assert f.size == sum(len(c) for c in FIRST.values())
    assert f.hash == bundle_hash(manifest)
    assert f.path.endswith("pub/export/rig") and f.project == env.task.project
    assert response.json()["kind"] == "bundle" and response.json()["manifest"] == manifest


@pytest.mark.django_db
def test_update_touches_only_what_changed(api_client, env):
    first, _ = _register(api_client, env, FIRST)
    folder = _folder(env)
    (os.path.join(folder, "notes.txt") and open(os.path.join(folder, "notes.txt"), "w")).write("mine")
    os.utime(os.path.join(folder, "a.ma"), (1_000_000, 1_000_000))  # make a.ma's mtime recognisable
    os.utime(os.path.join(folder, "notes.txt"), (2_000_000, 2_000_000))

    second = {"a.ma": b"alpha", "b.ma": b"bravo CHANGED", "d.ma": b"delta"}  # c.mb removed
    response, tmps = _register(api_client, env, second, tmp_for=["b.ma", "d.ma"])
    assert response.status_code == status.HTTP_200_OK, response.json()
    assert response.data["id"] == first.data["id"]
    assert _listing(env) == ["a.ma", "b.ma", "d.ma", "notes.txt"]  # c gone, unknown file kept
    assert _read(env, "b.ma") == b"bravo CHANGED" and _read(env, "d.ma") == b"delta"
    assert os.stat(os.path.join(folder, "a.ma")).st_mtime == 1_000_000  # not rewritten
    assert os.stat(os.path.join(folder, "notes.txt")).st_mtime == 2_000_000
    assert os.stat(os.path.join(folder, "d.ma")).st_mode & stat.S_IWUSR == 0
    assert not any(os.path.exists(t) for t in tmps)
    f = File.objects.get(pk=first.data["id"])
    assert [m["name"] for m in f.manifest] == ["a.ma", "b.ma", "d.ma"]
    assert f.size == 5 + 13 + 5 and f.hash == bundle_hash(f.manifest)
    assert File.objects.count() == 1


@pytest.mark.django_db
def test_unknown_files_in_the_folder_are_never_deleted(api_client, env):
    _register(api_client, env, {"a.ma": b"alpha"})
    stray = os.path.join(_folder(env), "b.ma")  # looks like a member, but was never registered
    with open(stray, "wb") as fh:
        fh.write(b"not ours")
    # the new manifest drops a.ma and does not name b.ma
    response, _ = _register(api_client, env, {"c.ma": b"charlie"})
    assert response.status_code == status.HTTP_200_OK
    assert _listing(env) == ["b.ma", "c.ma"]
    assert _read(env, "b.ma") == b"not ours"


@pytest.mark.django_db
def test_identical_bundle_is_a_no_op(api_client, env):
    first, _ = _register(api_client, env, FIRST)
    folder = _folder(env)
    for name in FIRST:
        os.utime(os.path.join(folder, name), (1_000_000, 1_000_000))
    response, tmps = _register(api_client, env, FIRST)
    assert response.status_code == status.HTTP_200_OK
    assert response.data["id"] == first.data["id"]
    assert not any(os.path.exists(t) for t in tmps)
    assert _listing(env) == ["a.ma", "b.ma", "c.mb"]
    assert all(os.stat(os.path.join(folder, n)).st_mtime == 1_000_000 for n in FIRST)


@pytest.mark.django_db
def test_one_bad_hash_fails_everything_and_changes_nothing(api_client, env):
    first, _ = _register(api_client, env, FIRST)
    before = File.objects.get(pk=first.data["id"])
    second = {"a.ma": b"alpha", "b.ma": b"bravo v2", "d.ma": b"delta"}
    folder = _folder(env)
    tmp_names = {}
    for name, content in second.items():
        if name == "a.ma":
            continue
        tmp_names[name] = f"{name}.{uuid.uuid4().hex}.tmp"
        # d.ma's temp holds other bytes than the manifest declares (same size)
        written = b"DELTA" if name == "d.ma" else content
        with open(os.path.join(folder, tmp_names[name]), "wb") as fh:
            fh.write(written)
    response = api_client.post(reverse("file-register"), {
        "task_id": str(env.task.id), "role": "export", "kind": "bundle",
        "export_name": "rig", "file_type_name": "ma", "tmp_names": tmp_names,
        "manifest": [{"name": n, "size": len(c), "hash": _sha(c)} for n, c in second.items()],
    })
    assert response.status_code == status.HTTP_409_CONFLICT
    body = response.json()
    assert (body["code"], body["reason"], body["member"]) == ("verification_failed", "hash", "d.ma")
    assert _listing(env) == ["a.ma", "b.ma", "c.mb"]  # no temp files left, nothing applied
    assert _read(env, "b.ma") == b"bravo"
    after = File.objects.get(pk=first.data["id"])
    assert (after.manifest, after.hash, after.size) == (before.manifest, before.hash, before.size)


@pytest.mark.django_db
def test_missing_temp_for_a_changed_member_is_409(api_client, env):
    response, tmps = _register(api_client, env, FIRST, tmp_for=["a.ma", "b.ma"])
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["reason"] == "missing" and response.json()["member"] == "c.mb"
    assert File.objects.count() == 0 and _listing(env) == []


@pytest.mark.django_db
def test_extension_must_belong_to_the_file_type(api_client, env):
    response, tmps = _register(api_client, env, {"a.ma": b"x", "run.exe": b"y"})
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert File.objects.count() == 0 and _listing(env) == []


@pytest.mark.django_db
@pytest.mark.parametrize(
    "name", ["../a.ma", "sub/a.ma", "a b.ma", "con.ma", "a..ma.", "-a.ma", "x.tmp", ""]
)
def test_bad_member_name_is_400(api_client, env, name):
    response = api_client.post(reverse("file-register"), {
        "task_id": str(env.task.id), "role": "export", "kind": "bundle",
        "export_name": "rig", "file_type_name": "ma", "tmp_names": {},
        "manifest": [{"name": name, "size": 1, "hash": _sha(b"x")}],
    })
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert File.objects.count() == 0


@pytest.mark.django_db
def test_duplicate_member_names_are_400_names_are_lowercased(api_client, env):
    entry = {"size": 1, "hash": _sha(b"x")}
    response = api_client.post(reverse("file-register"), {
        "task_id": str(env.task.id), "role": "export", "kind": "bundle",
        "export_name": "rig", "file_type_name": "ma", "tmp_names": {},
        "manifest": [{"name": "A.ma", **entry}, {"name": "a.MA", **entry}],
    })
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    ok, _ = _register(api_client, env, {"Upper.MA": b"x"})
    assert ok.status_code == status.HTTP_201_CREATED
    assert _listing(env) == ["upper.ma"]


@pytest.mark.django_db
def test_bundle_after_single_export_of_the_same_name_conflicts(api_client, env):
    folder = _folder(env)
    os.makedirs(folder)
    tmp_name = f"{_single_name(env)}.{uuid.uuid4().hex}.tmp"
    with open(os.path.join(folder, tmp_name), "wb") as fh:
        fh.write(b"single")
    single = api_client.post(reverse("file-register"), {
        "task_id": str(env.task.id), "role": "export", "export_name": "rig",
        "file_type_name": "ma", "hash": _sha(b"single"), "size": 6, "tmp_name": tmp_name,
    })
    assert single.status_code == status.HTTP_201_CREATED, single.json()
    response, tmps = _register(api_client, env, {"a.ma": b"alpha"})
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["code"] == "path_conflict"
    assert response.json()["existing_file"] == single.data["id"]
    assert not any(os.path.exists(t) for t in tmps)
    assert _listing(env) == [_single_name(env)]


@pytest.mark.django_db
def test_single_export_after_bundle_of_the_same_name_conflicts(api_client, env):
    bundle, _ = _register(api_client, env, {"a.ma": b"alpha"})
    folder = _folder(env)
    tmp_name = f"{_single_name(env)}.{uuid.uuid4().hex}.tmp"
    with open(os.path.join(folder, tmp_name), "wb") as fh:
        fh.write(b"single")
    single = api_client.post(reverse("file-register"), {
        "task_id": str(env.task.id), "role": "export", "export_name": "rig",
        "file_type_name": "ma", "hash": _sha(b"single"), "size": 6, "tmp_name": tmp_name,
    })
    assert single.status_code == status.HTTP_409_CONFLICT
    assert single.json()["code"] == "path_conflict"
    assert single.json()["existing_file"] == bundle.data["id"]
    assert _listing(env) == ["a.ma"]  # the single's temp file was deleted too


@pytest.mark.django_db
def test_only_exports_can_be_bundles(api_client, env):
    response = api_client.post(reverse("file-register"), {
        "version_id": str(env.id), "role": "publish", "kind": "bundle",
        "file_type_name": "ma", "tmp_names": {},
        "manifest": [{"name": "a.ma", "size": 1, "hash": _sha(b"x")}],
    })
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert File.objects.count() == 0


@pytest.mark.django_db
def test_unknown_kind_is_400(api_client, env):
    response = api_client.post(reverse("file-register"), {"kind": "pile", "role": "export"})
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_failed_move_midway_records_what_is_on_disk(api_client, env, monkeypatch):
    real = os.replace
    calls = {"n": 0}

    def flaky(src, dst):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("disk went away")
        return real(src, dst)

    monkeypatch.setattr("files.bundles.os.replace", flaky)
    response, tmps = _register(api_client, env, FIRST)
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["code"] == "apply_failed"
    assert _listing(env) == ["a.ma"]  # a.ma landed, the remaining temp files are gone
    f = File.objects.get(pk=response.json()["file"])
    assert f.save_status == "copy_failed"
    assert [m["name"] for m in f.manifest] == ["a.ma"]
    assert f.size == 5 and f.hash == bundle_hash(f.manifest)


@pytest.mark.django_db
def test_failed_move_on_an_update_keeps_old_members_in_the_manifest(
    api_client, env, monkeypatch
):
    first, _ = _register(api_client, env, FIRST)
    real = os.replace
    monkeypatch.setattr(
        "files.bundles.os.replace",
        lambda s, d: (_ for _ in ()).throw(OSError("nope")) if d.endswith("b.ma") else real(s, d),
    )
    second = {"a.ma": b"alpha 2", "b.ma": b"bravo 2"}  # c.mb would be removed
    response, _ = _register(api_client, env, second)
    assert response.status_code == status.HTTP_409_CONFLICT
    f = File.objects.get(pk=first.data["id"])
    assert f.save_status == "copy_failed"
    # a.ma was replaced; b.ma kept its old bytes; c.mb was never removed
    assert {m["name"]: m["hash"] for m in f.manifest} == {
        "a.ma": _sha(b"alpha 2"), "b.ma": _sha(b"bravo"), "c.mb": _sha(b"charlie"),
    }
    assert _read(env, "b.ma") == b"bravo" and "c.mb" in _listing(env)


def _replace_member(env, name, content):
    path = os.path.join(_folder(env), name)
    if os.path.exists(path):
        os.remove(path)
    with open(path, "wb") as fh:
        fh.write(content)


@pytest.mark.django_db
def test_identical_manifest_still_stats_every_member(api_client, env):
    first, _ = _register(api_client, env, FIRST)
    os.remove(os.path.join(_folder(env), "b.ma"))
    response, _ = _register(api_client, env, FIRST, tmp_for=[])  # same manifest, no temp files
    assert response.status_code == status.HTTP_409_CONFLICT
    body = response.json()
    assert (body["code"], body["reason"], body["member"]) == ("verification_failed", "missing", "b.ma")

    _replace_member(env, "b.ma", b"bravo")  # back in place...
    _replace_member(env, "c.mb", b"much longer than charlie")  # ...but this one has another size
    response, _ = _register(api_client, env, FIRST, tmp_for=[])
    assert response.status_code == status.HTTP_409_CONFLICT
    body = response.json()
    assert (body["reason"], body["member"]) == ("size", "c.mb")
    assert _read(env, "c.mb") == b"much longer than charlie"  # nothing was changed


@pytest.mark.django_db
def test_identical_manifest_with_a_temp_file_repairs_the_member(api_client, env):
    first, _ = _register(api_client, env, FIRST)
    os.remove(os.path.join(_folder(env), "b.ma"))
    response, tmps = _register(api_client, env, FIRST, tmp_for=["b.ma"])
    assert response.status_code == status.HTTP_200_OK
    assert response.data["id"] == first.data["id"]
    assert _read(env, "b.ma") == b"bravo" and _listing(env) == ["a.ma", "b.ma", "c.mb"]


@pytest.mark.django_db
def test_identical_manifest_all_in_place_is_still_a_no_op(api_client, env):
    first, _ = _register(api_client, env, FIRST)
    response, _ = _register(api_client, env, FIRST, tmp_for=[])
    assert response.status_code == status.HTTP_200_OK
    assert response.data["id"] == first.data["id"]
