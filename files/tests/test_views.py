import pytest
import uuid
import hashlib


from django.urls import reverse
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework import status

from users.tests.factories import UserFactory
from tasks.tests.factories import VersionFactory, TaskFactory
from productions.tests.factories import CutUnitFactory
from files.models import File
from files.tests.factories import FileTypeFactory, FileFactory
from tasks.tests.scenarios import shot_version


@pytest.mark.django_db
def test_upload_requires_authentication(api_client):
    version = VersionFactory(task=TaskFactory(cut_unit=CutUnitFactory()))
    response = api_client.post(
        reverse("file-upload"),
        {
            "version_id": str(version.id),
            "role": "publish",
            "file_type": "ma",
            "hash": "x",
            "file": SimpleUploadedFile("scene.ma", b"bytes"),
        },
        format="multipart",
    )
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


@pytest.mark.django_db
def test_upload_missing_file_returns_400(api_client):
    user = UserFactory()
    version = VersionFactory(task=TaskFactory(cut_unit=CutUnitFactory()))
    api_client.force_authenticate(user=user)
    version.task.cut_unit.project.team.add(user)
    response = api_client.post(
        reverse("file-upload"),
        {
            "version_id": str(version.id),
            "role": "publish",
            "file_type_name": "ma",
            "hash": "x",
        },
        format="multipart",
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_upload_missing_version_returns_404(api_client):
    user = UserFactory()
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("file-upload"),
        {
            "version_id": str(uuid.uuid4()),
            "role": "publish",
            "file_type": "ma",
            "hash": "x",
            "file": SimpleUploadedFile("scene.ma", b"bytes"),
        },
        format="multipart",
    )
    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.fixture
def upload_env(api_client, settings, tmp_path):
    settings.FILE_STAGING_ROOT = str(tmp_path / "staging")
    settings.FILE_COPY_MODE = "inline"
    version = shot_version(root_dir=str(tmp_path / "prj"))
    user = UserFactory()
    version.task.project.team.add(user)
    api_client.force_authenticate(user=user)
    return version


def _post_upload(api_client, version, content=b"dedup me", name="scene.ma", **extra):
    return api_client.post(
        reverse("file-upload"),
        {
            "version_id": str(version.id),
            "role": "publish",
            "file_type_name": "ma",
            "hash": hashlib.sha256(content).hexdigest(),
            "file": SimpleUploadedFile(name, content),
            **extra,
        },
        format="multipart",
    )


@pytest.mark.django_db
def test_upload_stores_relative_path_and_project(api_client, upload_env):
    response = _post_upload(api_client, upload_env, suffix="Diffuse")
    assert response.status_code == status.HTTP_201_CREATED, response.json()
    assert not response.data["path"].startswith("/")
    assert response.data["suffix"] == "diffuse"
    assert response.data["name"].endswith("_diffuse.ma")
    assert File.objects.get(pk=response.data["id"]).project == upload_env.task.project


@pytest.mark.django_db
def test_upload_returns_existing_file_with_200_on_dedup_hit(api_client, upload_env):
    first = _post_upload(api_client, upload_env)
    second = _post_upload(api_client, upload_env)
    assert second.status_code == status.HTTP_200_OK
    assert second.data["id"] == first.data["id"]


@pytest.mark.django_db
def test_upload_same_path_different_hash_returns_409(api_client, upload_env):
    first = _post_upload(api_client, upload_env, content=b"one")
    response = _post_upload(api_client, upload_env, content=b"two")
    assert response.status_code == status.HTTP_409_CONFLICT
    body = response.json()
    assert body["code"] == "path_conflict"
    assert body["existing_file"] == first.data["id"]
    assert body["detail"]


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["wip", "master"])
def test_upload_rejects_wip_and_master_roles(api_client, upload_env, role):
    response = _post_upload(api_client, upload_env, role=role)
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_upload_bad_suffix_returns_400(api_client, upload_env):
    response = _post_upload(api_client, upload_env, suffix="a b")
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_download_not_implemented_returns_501(api_client):
    # This is obviously TEMPORARY!!!
    user = UserFactory()
    file_obj = FileFactory()
    api_client.force_authenticate(user=user)
    response = api_client.get(reverse("file-download", args=[file_obj.id]))
    assert response.status_code == status.HTTP_501_NOT_IMPLEMENTED


@pytest.mark.django_db
def test_filetype_create_requires_admin(api_client):
    user = UserFactory(role=None)
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("filetype-list"), {"name": "nk", "extensions": ["nk"], "package": False}
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_linkfile_prevents_self_reference(api_client):
    user = UserFactory()
    file_obj = FileFactory()
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("linkfile-list"),
        {
            "source": str(file_obj.id),
            "target": str(file_obj.id),
        },
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_annotation_create_and_retrieve(api_client):
    user = UserFactory()
    file_obj = FileFactory()
    file_obj.project.team.add(user)  # annotations are scoped to the file's project
    api_client.force_authenticate(user=user)

    create = api_client.post(
        reverse("annotation-list"),
        {
            "file": str(file_obj.id),
            "annotations": {"frame_10": "circle drawn here"},
        },
    )
    assert create.status_code == status.HTTP_201_CREATED

    retrieve = api_client.get(reverse("annotation-detail", args=[create.data["id"]]))
    assert retrieve.status_code == status.HTTP_200_OK
    assert retrieve.data["annotations"] == {"frame_10": "circle drawn here"}
