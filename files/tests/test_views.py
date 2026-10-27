import pytest
import uuid
import hashlib
import sys
from unittest import mock


from django.urls import reverse
from django.core.files.uploadedfile import SimpleUploadedFile
from rest_framework import status

from users.tests.factories import UserFactory
from tasks.tests.factories import VersionFactory, TaskFactory
from productions.tests.factories import CutUnitFactory
from files.tests.factories import FileTypeFactory, FileFactory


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


@pytest.mark.django_db
def test_upload_returns_existing_file_on_dedup_hit(api_client, settings, tmp_path):
    settings.FILE_STAGING_ROOT = str(tmp_path)
    user = UserFactory()
    FileTypeFactory(name="ma")
    version = VersionFactory(task=TaskFactory(cut_unit=CutUnitFactory()))
    content = b"dedup me"
    file_hash = hashlib.sha256(content).hexdigest()
    target_path = str(tmp_path / "prod" / "scene.ma")
    existing = FileFactory(
        path=target_path,
        hash=file_hash,
        upload_status="uploaded",
        project=version.task.cut_unit.project,
    )

    fake_naming = mock.MagicMock()
    fake_naming.generate_filename.return_value = "scene.ma"
    fake_naming.generate_folder_path.return_value = target_path

    api_client.force_authenticate(user=user)
    version.task.cut_unit.project.team.add(user)
    with mock.patch.dict(
        sys.modules, {"utils": mock.MagicMock(), "utils.naming": fake_naming}
    ):
        response = api_client.post(
            reverse("file-upload"),
            {
                "version_id": str(version.id),
                "role": "publish",
                "file_type_name": "ma",
                "hash": file_hash,
                "file": SimpleUploadedFile("scene.ma", content),
            },
            format="multipart",
        )

    assert response.status_code == status.HTTP_201_CREATED
    assert response.data["id"] == str(existing.id)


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
    api_client.force_authenticate(user=user)

    create = api_client.post(
        reverse("annotation-list"),
        {
            "file": str(file_obj.id),
            "annotations": {"frame_10": "circle drawn here"},
        },
        format="json",
    )
    assert create.status_code == status.HTTP_201_CREATED

    retrieve = api_client.get(reverse("annotation-detail", args=[create.data["id"]]))
    assert retrieve.status_code == status.HTTP_200_OK
    assert retrieve.data["annotations"] == {"frame_10": "circle drawn here"}
