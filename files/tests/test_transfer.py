import hashlib
import os
import uuid

import pytest
from django.conf import settings as dj_settings
from django.urls import reverse
from rest_framework import status

from files.models import File
from files.tests.test_bundles import FIRST, _sha
from tasks.services import generate_path
from tasks.tests.scenarios import shot_version
from users.tests.factories import ClientRoleFactory, UserFactory


@pytest.fixture
def env(api_client, settings):
    settings.FILE_COPY_MODE = "inline"
    version = shot_version(root_dir="prj")
    user = UserFactory()
    version.task.project.team.add(user)
    api_client.force_authenticate(user=user)
    return version


def _storage(api_client, **params):
    return api_client.get(reverse("storage-list"), params)


# --- storage endpoint -------------------------------------------------------------


@pytest.mark.django_db
def test_storage_creates_the_probe_once_and_repeats_the_token(api_client, env):
    probe = os.path.join(dj_settings.SERVER_STORAGE_ROOT, ".shepherd_probe")
    assert not os.path.exists(probe)
    first = _storage(api_client, platform="windows")
    assert first.status_code == status.HTTP_200_OK, first.json()
    token = first.json()["token"]
    assert token and open(probe).read().strip() == token
    again = _storage(api_client, platform="linux")
    assert again.json()["token"] == token
    assert open(probe).read().strip() == token
    # nothing else was left behind in the storage root
    assert os.listdir(dj_settings.SERVER_STORAGE_ROOT) == [".shepherd_probe"]


@pytest.mark.django_db
def test_storage_returns_the_root_and_probe_path_in_platform_form(api_client, env):
    win = _storage(api_client, platform="windows").json()
    assert win["root"] == "P:\\" and win["probe_path"] == "P:\\.shepherd_probe"
    lin = _storage(api_client, platform="linux").json()
    assert lin["root"] == "/mnt/prod" and lin["probe_path"] == "/mnt/prod/.shepherd_probe"
    mac = _storage(api_client, platform="darwin").json()
    assert mac["probe_path"] == "/Volumes/prod/.shepherd_probe"


@pytest.mark.django_db
@pytest.mark.parametrize("params", [{"platform": "amiga"}, {}])
def test_storage_unknown_or_missing_platform_is_400(api_client, env, params):
    assert _storage(api_client, **params).status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_storage_is_staff_only(api_client, env):
    client_user = UserFactory(role=ClientRoleFactory())
    api_client.force_authenticate(user=client_user)
    assert _storage(api_client, platform="linux").status_code == status.HTTP_403_FORBIDDEN
    api_client.force_authenticate(user=None)
    assert _storage(api_client, platform="linux").status_code == status.HTTP_401_UNAUTHORIZED


# --- generate-path method ---------------------------------------------------------


def _gen(api_client, env, **data):
    return api_client.post(
        reverse("task-generate-path-action", args=[env.task.id]),
        {"version_id": str(env.id), "role": "publish", "file_type": "ma", **data},
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    "site,data,method",
    [
        ("studio", {"platform": "linux", "share_ok": True}, "direct"),
        ("studio", {"platform": "linux", "share_ok": "true"}, "direct"),
        ("studio", {"platform": "linux", "share_ok": False}, "http"),
        ("studio", {"platform": "linux"}, "http"),
        ("studio", {"share_ok": True}, "http"),  # no platform
        ("remote", {"platform": "linux", "share_ok": True}, "http"),
        ("remote", {}, "http"),
    ],
)
def test_generate_path_method(api_client, env, site, data, method):
    user = UserFactory(site=site)
    env.task.project.team.add(user)
    api_client.force_authenticate(user=user)
    response = _gen(api_client, env, **data)
    assert response.status_code == status.HTTP_200_OK
    assert response.json()["method"] == method


# --- register: remote users -------------------------------------------------------


@pytest.mark.django_db
def test_remote_user_cannot_register(api_client, env):
    user = UserFactory(site="remote")
    env.task.project.team.add(user)
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("file-register"),
        {"version_id": str(env.id), "role": "publish", "file_type_name": "ma"},
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert response.json()["code"] == "remote_site"
    bundle = api_client.post(
        reverse("file-register"),
        {"task_id": str(env.task.id), "role": "export", "kind": "bundle"},
    )
    assert bundle.status_code == status.HTTP_403_FORBIDDEN
    assert File.objects.count() == 0


# --- TRANSFER_TMP_LOCATION --------------------------------------------------------


def _root():
    return dj_settings.SERVER_STORAGE_ROOT


def _single_tmp(env, content, tmp_dir):
    info = generate_path(env, role="publish", ext="ma")
    final = os.path.join(_root(), "prj", info["path"])
    tmp_name = f"{os.path.basename(final)}.{uuid.uuid4().hex}.tmp"
    os.makedirs(tmp_dir, exist_ok=True)
    tmp_path = os.path.join(tmp_dir, tmp_name)
    with open(tmp_path, "wb") as fh:
        fh.write(content)
    return tmp_name, final, tmp_path


def _register_single(api_client, env, tmp_name, content):
    return api_client.post(reverse("file-register"), {
        "version_id": str(env.id), "role": "publish", "file_type_name": "ma",
        "hash": hashlib.sha256(content).hexdigest(), "size": len(content),
        "tmp_name": tmp_name,
    })


@pytest.mark.django_db
def test_staging_mode_registers_a_single_file_from_the_staging_folder(api_client, env, settings):
    settings.TRANSFER_TMP_LOCATION = "staging"
    tmp_name, final, tmp_path = _single_tmp(env, b"maya", os.path.join(_root(), "_staging"))
    assert not os.path.exists(os.path.dirname(final))  # the final folder isn't there yet
    response = _register_single(api_client, env, tmp_name, b"maya")
    assert response.status_code == status.HTTP_201_CREATED, response.json()
    assert open(final, "rb").read() == b"maya"
    assert not os.path.exists(tmp_path)
    assert os.listdir(os.path.join(_root(), "_staging")) == []


@pytest.mark.django_db
def test_staging_mode_does_not_look_next_to_the_final_path(api_client, env, settings):
    settings.TRANSFER_TMP_LOCATION = "staging"
    tmp_name, final, tmp_path = _single_tmp(
        env, b"maya", os.path.dirname(os.path.join(_root(), "prj", generate_path(env, role="publish", ext="ma")["path"]))
    )
    response = _register_single(api_client, env, tmp_name, b"maya")
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["reason"] == "missing"
    assert os.path.exists(tmp_path)  # not where we look, so not ours to delete


@pytest.mark.django_db
def test_staging_mode_failed_verification_deletes_the_staged_tmp(api_client, env, settings):
    settings.TRANSFER_TMP_LOCATION = "staging"
    tmp_name, final, tmp_path = _single_tmp(env, b"maya", os.path.join(_root(), "_staging"))
    response = _register_single(api_client, env, tmp_name, b"mayX")  # hash differs
    assert response.status_code == status.HTTP_409_CONFLICT
    assert not os.path.exists(tmp_path) and not os.path.exists(final)


@pytest.mark.django_db
def test_staging_mode_registers_a_bundle_from_the_staging_folder(api_client, env, settings):
    settings.TRANSFER_TMP_LOCATION = "staging"
    staging = os.path.join(_root(), "_staging")
    os.makedirs(staging)
    tmp_names = {}
    for name, content in FIRST.items():
        tmp_names[name] = f"{name}.{uuid.uuid4().hex}.tmp"
        with open(os.path.join(staging, tmp_names[name]), "wb") as fh:
            fh.write(content)
    response = api_client.post(reverse("file-register"), {
        "task_id": str(env.task.id), "role": "export", "kind": "bundle",
        "export_name": "rig", "file_type_name": "ma", "tmp_names": tmp_names,
        "manifest": [{"name": n, "size": len(c), "hash": _sha(c)} for n, c in FIRST.items()],
    })
    assert response.status_code == status.HTTP_201_CREATED, response.json()
    folder = os.path.join(
        _root(), "prj",
        generate_path(None, role="export", ext="ma", export_name="rig", task=env.task)["directory"],
    )
    assert sorted(os.listdir(folder)) == ["a.ma", "b.ma", "c.mb"]
    assert open(os.path.join(folder, "b.ma"), "rb").read() == b"bravo"
    assert os.listdir(staging) == []


@pytest.mark.django_db
def test_generate_path_gives_tmp_dir_only_in_staging_mode_with_a_platform(api_client, env, settings):
    settings.TRANSFER_TMP_LOCATION = "staging"
    body = _gen(api_client, env, platform="windows").json()
    assert body["tmp_dir"] == "P:\\_staging"
    assert os.path.isdir(os.path.join(_root(), "_staging"))  # made for the client to write into
    assert _gen(api_client, env, platform="linux").json()["tmp_dir"] == "/mnt/prod/_staging"
    assert "tmp_dir" not in _gen(api_client, env).json()  # no platform, no tmp_dir


@pytest.mark.django_db
def test_inplace_mode_is_unchanged(api_client, env, settings):
    assert settings.TRANSFER_TMP_LOCATION == "inplace"
    assert "tmp_dir" not in _gen(api_client, env, platform="windows").json()
    info = generate_path(env, role="publish", ext="ma")
    final_dir = os.path.dirname(os.path.join(_root(), "prj", info["path"]))
    tmp_name, final, tmp_path = _single_tmp(env, b"maya", final_dir)
    response = _register_single(api_client, env, tmp_name, b"maya")
    assert response.status_code == status.HTTP_201_CREATED
    assert open(final, "rb").read() == b"maya" and not os.path.exists(tmp_path)
    assert not os.path.exists(os.path.join(_root(), "_staging"))


@pytest.mark.django_db
def test_unknown_tmp_location_is_a_config_error(api_client, env, settings):
    from django.core.exceptions import ImproperlyConfigured

    settings.TRANSFER_TMP_LOCATION = "somewhere"
    with pytest.raises(ImproperlyConfigured):
        _gen(api_client, env, platform="linux")
