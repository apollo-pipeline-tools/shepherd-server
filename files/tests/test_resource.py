import hashlib
import os
import uuid

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework import status

from files.models import File
from tasks.services import generate_path
from tasks.tests.scenarios import shot_version
from users.tests.factories import UserFactory
from django.conf import settings as dj_settings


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


def _upload(api_client, env, content=b"tex", **extra):
    data = {
        "task_id": str(env.task.id), "role": "resource", "suffix": "bark",
        "file_type_name": "ma", "hash": _sha(content),
        "file": SimpleUploadedFile("t.ma", content), **extra,
    }
    data = {k: v for k, v in data.items() if v is not None}
    return api_client.post(reverse("file-upload"), data, format="multipart")


@pytest.mark.django_db
def test_generate_path_for_a_resource_needs_no_version(api_client, env):
    response = api_client.post(
        reverse("task-generate-path-action", args=[env.task.id]),
        {"role": "resource", "file_type": "ma", "suffix": "Bark"},
    )
    assert response.status_code == status.HTTP_200_OK, response.json()
    body = response.json()
    assert body["name"] == "prj_sh010_anm_bark.ma" and "/res/" in body["path"]
    assert "v001" not in body["path"]


@pytest.mark.django_db
def test_generate_path_for_a_resource_refuses_a_version(api_client, env):
    response = api_client.post(
        reverse("task-generate-path-action", args=[env.task.id]),
        {"role": "resource", "file_type": "ma", "suffix": "bark", "version_id": str(env.id)},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_upload_resource_with_task_and_suffix_only(api_client, env):
    response = _upload(api_client, env)
    assert response.status_code == status.HTTP_201_CREATED, response.json()
    f = File.objects.get(pk=response.json()["id"])
    assert (f.role, f.suffix, f.task_id) == ("resource", "bark", env.task.id)
    assert f.versions.count() == 0 and f.commits.count() == 0  # belongs to the task alone
    again = _upload(api_client, env)
    assert again.status_code == status.HTTP_200_OK and again.json()["id"] == response.json()["id"]
    assert File.objects.count() == 1


@pytest.mark.django_db
def test_upload_resource_needs_task_id_and_a_suffix(api_client, env):
    assert _upload(api_client, env, task_id=None).status_code == status.HTTP_400_BAD_REQUEST
    no_suffix = _upload(api_client, env, suffix=None)
    assert no_suffix.status_code == status.HTTP_400_BAD_REQUEST
    assert no_suffix.json()["code"] == "naming_error"
    assert File.objects.count() == 0


@pytest.mark.django_db
def test_upload_resource_refuses_a_version_id(api_client, env):
    response = _upload(api_client, env, version_id=str(env.id))
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert File.objects.count() == 0


@pytest.mark.django_db
def test_register_resource_with_task_and_suffix_only(api_client, env):
    info = generate_path(None, role="resource", ext="ma", suffix="bark", task=env.task)
    final = os.path.join(dj_settings.SERVER_STORAGE_ROOT, "prj", info["path"])
    os.makedirs(os.path.dirname(final))
    tmp_name = f"{os.path.basename(final)}.{uuid.uuid4().hex}.tmp"
    with open(os.path.join(os.path.dirname(final), tmp_name), "wb") as fh:
        fh.write(b"tex")
    response = api_client.post(reverse("file-register"), {
        "task_id": str(env.task.id), "role": "resource", "suffix": "bark",
        "file_type_name": "ma", "hash": _sha(b"tex"), "size": 3, "tmp_name": tmp_name,
    })
    assert response.status_code == status.HTTP_201_CREATED, response.json()
    assert open(final, "rb").read() == b"tex"
    f = File.objects.get(pk=response.json()["id"])
    assert f.save_status == "copy_successful" and f.versions.count() == 0
