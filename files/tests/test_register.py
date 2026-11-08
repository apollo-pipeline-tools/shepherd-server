import hashlib
import os
import stat
import uuid

import pytest
from django.urls import reverse
from rest_framework import status

from files.models import File
from tasks.services import finalize_publish, generate_path
from tasks.tests.scenarios import shot_version
from users.tests.factories import UserFactory


@pytest.fixture
def env(api_client, settings, tmp_path):
    """A shot version in project folder prj under SERVER_STORAGE_ROOT (= tmp_path)."""
    settings.FILE_COPY_MODE = "inline"
    version = shot_version(root_dir="prj")
    user = UserFactory()
    version.task.project.team.add(user)
    api_client.force_authenticate(user=user)
    return version


def _sha(content):
    return hashlib.sha256(content).hexdigest()


def _tmp(version, content=b"maya bytes", role="publish", **kw):
    """Write a client-style temp file next to where the file belongs.
    Returns (tmp_name, final_path, tmp_path)."""
    from django.conf import settings

    info = generate_path(
        None if role == "export" else version,
        role=role,
        ext="ma",
        task=version.task if role == "export" else None,
        **kw,
    )
    final = os.path.join(settings.SERVER_STORAGE_ROOT, "prj", info["path"])
    os.makedirs(os.path.dirname(final), exist_ok=True)
    tmp_name = f"{os.path.basename(final)}.{uuid.uuid4().hex}.tmp"
    tmp_path = os.path.join(os.path.dirname(final), tmp_name)
    with open(tmp_path, "wb") as fh:
        fh.write(content)
    return tmp_name, final, tmp_path


def _register(api_client, version, tmp_name, content=b"maya bytes", **extra):
    body = {
        "version_id": str(version.id),
        "role": "publish",
        "file_type_name": "ma",
        "hash": _sha(content),
        "size": len(content),
        "tmp_name": tmp_name,
        **extra,
    }
    return api_client.post(reverse("file-register"), body)


@pytest.mark.django_db
def test_register_publish_moves_tmp_into_place_read_only(api_client, env):
    tmp_name, final, tmp_path = _tmp(env)
    response = _register(api_client, env, tmp_name)
    assert response.status_code == status.HTTP_201_CREATED, response.json()
    assert open(final, "rb").read() == b"maya bytes"
    assert not os.path.exists(tmp_path)
    assert os.stat(final).st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH) == 0
    f = File.objects.get(pk=response.data["id"])
    assert (f.upload_status, f.save_status) == ("uploaded", "copy_successful")
    assert f.hash == _sha(b"maya bytes") and f.size == len(b"maya bytes")
    assert f.project == env.task.project and not f.path.startswith("/")
    # the registered file publishes like an uploaded one
    assert finalize_publish(env, [f.id]).publish_status == "complete"


@pytest.mark.django_db
@pytest.mark.parametrize("reason", ["size", "hash"])
def test_register_verification_failure_is_409_and_deletes_tmp(api_client, env, reason):
    tmp_name, final, tmp_path = _tmp(env, b"actual bytes")
    declared = b"declared by" if reason == "size" else b"actual byteZ"  # same length for hash
    response = _register(api_client, env, tmp_name, content=declared)
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["code"] == "verification_failed"
    assert response.json()["reason"] == reason
    assert not os.path.exists(tmp_path) and not os.path.exists(final)
    assert File.objects.count() == 0


@pytest.mark.django_db
def test_register_missing_tmp_is_409_missing(api_client, env):
    tmp_name, final, tmp_path = _tmp(env)
    os.remove(tmp_path)
    response = _register(api_client, env, tmp_name)
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["reason"] == "missing"
    assert not os.path.exists(final)


@pytest.mark.django_db
def test_register_with_hash_check_off_still_catches_size(api_client, env, settings):
    settings.REGISTER_VERIFY_HASH = False
    tmp_name, final, tmp_path = _tmp(env, b"actual bytes")
    response = _register(api_client, env, tmp_name, content=b"declared by")
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["reason"] == "size"
    assert not os.path.exists(tmp_path) and not os.path.exists(final)


@pytest.mark.django_db
def test_register_with_hash_check_off_trusts_the_declared_hash(api_client, env, settings):
    settings.REGISTER_VERIFY_HASH = False
    tmp_name, final, _ = _tmp(env, b"actual bytes")
    response = _register(api_client, env, tmp_name, content=b"actual byteZ")  # same size
    assert response.status_code == status.HTTP_201_CREATED
    assert File.objects.get().hash == _sha(b"actual byteZ")
    assert os.path.exists(final)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad",
    [
        "../x.abc123.tmp",
        "sub/{name}.abc123.tmp",  # a different directory
        "{name}.abc123.tmp/..",
        "other_name.ma.abc123.tmp",  # not this file's final name
        "{name}.tmp",  # no hex part
        "{name}.nothex.tmp",
        "",
    ],
)
def test_register_bad_tmp_name_is_400(api_client, env, bad):
    tmp_name, final, tmp_path = _tmp(env)
    final_name = os.path.basename(final)
    response = _register(api_client, env, bad.format(name=final_name))
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert not os.path.exists(final)
    assert os.path.exists(tmp_path)  # a name that isn't ours is never touched
    assert File.objects.count() == 0


@pytest.mark.django_db
def test_register_symlink_tmp_is_refused(api_client, env, tmp_path):
    tmp_name, final, tmp_path_ = _tmp(env)
    os.remove(tmp_path_)
    secret = tmp_path / "secret.txt"
    secret.write_bytes(b"maya bytes")
    os.symlink(secret, tmp_path_)
    response = _register(api_client, env, tmp_name)
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["reason"] == "missing"
    assert secret.exists() and not os.path.exists(final)


@pytest.mark.django_db
def test_register_missing_size_or_hash_is_400(api_client, env):
    tmp_name, final, tmp_path = _tmp(env)
    for field in ("size", "hash"):
        body = {
            "version_id": str(env.id), "role": "publish", "file_type_name": "ma",
            "hash": _sha(b"maya bytes"), "size": 10, "tmp_name": tmp_name,
        }
        del body[field]
        response = api_client.post(reverse("file-register"), body)
        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert field in response.json()


@pytest.mark.django_db
def test_register_dedup_returns_existing_and_deletes_tmp(api_client, env):
    first_name, final, _ = _tmp(env)
    first = _register(api_client, env, first_name)
    second_name, _, second_tmp = _tmp(env)
    second = _register(api_client, env, second_name)
    assert second.status_code == status.HTTP_200_OK
    assert second.data["id"] == first.data["id"]
    assert not os.path.exists(second_tmp)
    assert open(final, "rb").read() == b"maya bytes"
    assert File.objects.count() == 1


@pytest.mark.django_db
def test_register_path_conflict_is_409_and_deletes_tmp(api_client, env):
    first_name, final, _ = _tmp(env, b"one")
    first = _register(api_client, env, first_name, content=b"one")
    second_name, _, second_tmp = _tmp(env, b"two")
    response = _register(api_client, env, second_name, content=b"two")
    assert response.status_code == status.HTTP_409_CONFLICT
    body = response.json()
    assert body["code"] == "path_conflict" and body["existing_file"] == first.data["id"]
    assert not os.path.exists(second_tmp)
    assert open(final, "rb").read() == b"one"  # the registered file is untouched


@pytest.mark.django_db
def test_register_publish_exists_deletes_tmp(api_client, env):
    tmp_name, final, tmp_path = _tmp(env)
    # a second publish file on the version: publish_exists
    first = _register(api_client, env, tmp_name)
    assert first.status_code == status.HTTP_201_CREATED
    other_name, _, other_tmp = _tmp(env, b"b", suffix="alt")
    response = _register(api_client, env, other_name, content=b"b", suffix="alt")
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["code"] == "publish_exists"
    assert not os.path.exists(other_tmp)


@pytest.mark.django_db
def test_register_re_export_replaces_in_place(api_client, env):
    def export(content):
        tmp_name, final, tmp_path = _tmp(env, content, role="export", export_name="camera")
        response = api_client.post(
            reverse("file-register"),
            {
                "task_id": str(env.task.id), "role": "export", "export_name": "camera",
                "file_type_name": "ma", "hash": _sha(content), "size": len(content),
                "tmp_name": tmp_name,
            },
        )
        return response, final, tmp_path

    first, final, _ = export(b"v1")
    assert first.status_code == status.HTTP_201_CREATED, first.json()
    second, final2, tmp2 = export(b"version two")
    assert second.status_code == status.HTTP_200_OK
    assert second.data["id"] == first.data["id"] and final2 == final
    assert open(final, "rb").read() == b"version two"
    assert not os.path.exists(tmp2)
    assert os.stat(final).st_mode & stat.S_IWUSR == 0
    f = File.objects.get(pk=first.data["id"])
    assert (f.hash, f.size, f.save_status) == (_sha(b"version two"), 11, "copy_successful")
    assert File.objects.count() == 1


@pytest.mark.django_db
def test_register_requires_staff(api_client, env):
    from users.tests.factories import ClientRoleFactory

    client_user = UserFactory(role=ClientRoleFactory())
    env.task.project.clients.add(client_user)
    api_client.force_authenticate(user=client_user)
    tmp_name, _, tmp_path = _tmp(env)
    assert _register(api_client, env, tmp_name).status_code == status.HTTP_403_FORBIDDEN
    assert os.path.exists(tmp_path)
