"""Project.root_dir: relative to SERVER_STORAGE_ROOT, validated, defaulting to the code."""

import pytest
from django.urls import reverse
from rest_framework import status

from files.storage import ProductionPathError, get_production_path
from files.tests.factories import FileFactory
from productions.models import Project
from productions.tests.factories import ProjectFactory
from users.tests.factories import AdminRoleFactory, UserFactory


@pytest.fixture
def admin(api_client):
    api_client.force_authenticate(user=UserFactory(role=AdminRoleFactory()))
    return api_client


def create(client, **fields):
    data = {"name": "P", "code": "newp", "production_type": "film", "status": "planning", **fields}
    return client.post(reverse("project-list"), data)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad",
    ["/abs/path", "\\abs", "C:\\prod\\x", "C:/prod", "D:x", "../up", "a/../b", "a/./b", "a//b", "a b", "a\\b", "con", "a/nul"],
)
def test_bad_root_dirs_are_400(admin, bad):
    response = create(admin, root_dir=bad)
    assert response.status_code == status.HTTP_400_BAD_REQUEST, bad
    assert "root_dir" in response.json()
    assert not Project.objects.filter(code="newp").exists()


@pytest.mark.django_db
@pytest.mark.parametrize("good", ["prj", "film/prj", "Film/Prj_2-x", "a/b/c"])
def test_good_root_dirs_are_stored_lowercase(admin, good):
    response = create(admin, root_dir=good)
    assert response.status_code == status.HTTP_201_CREATED, response.json()
    assert response.json()["root_dir"] == good.lower()


@pytest.mark.django_db
def test_blank_root_dir_defaults_to_the_code(admin):
    for fields in ({}, {"root_dir": ""}):
        Project.objects.all().delete()
        response = create(admin, **fields)
        assert response.status_code == status.HTTP_201_CREATED
        assert response.json()["root_dir"] == "newp"


@pytest.mark.django_db
@pytest.mark.parametrize("value", ["other", "/etc"])
def test_root_dir_cannot_change_after_create(admin, value):
    project = ProjectFactory(root_dir="ok")
    url = reverse("project-detail", args=[project.id])
    response = admin.patch(url, {"root_dir": value, "name": "Renamed"})
    assert response.status_code == status.HTTP_200_OK  # ignored, like other immutable fields
    assert response.json()["root_dir"] == "ok"
    project.refresh_from_db()
    assert (project.root_dir, project.name) == ("ok", "Renamed")


@pytest.mark.django_db
def test_production_path_is_under_server_storage_root(settings, tmp_path):
    settings.SERVER_STORAGE_ROOT = str(tmp_path / "store")
    f = FileFactory(project=ProjectFactory(root_dir="film/prj"), path="sh010/anm/a.ma")
    assert get_production_path(f) == str(tmp_path / "store" / "film" / "prj" / "sh010" / "anm" / "a.ma")


@pytest.mark.django_db
def test_production_path_refuses_escapes_and_legacy_absolute_roots(settings, tmp_path):
    settings.SERVER_STORAGE_ROOT = str(tmp_path / "store")
    legacy = ProjectFactory()
    Project.objects.filter(pk=legacy.pk).update(root_dir="/projects/old")  # bypasses validation
    with pytest.raises(ProductionPathError):
        get_production_path(FileFactory(project=Project.objects.get(pk=legacy.pk), path="a.ma"))
    with pytest.raises(ProductionPathError):  # a path that climbs out of the project folder
        get_production_path(FileFactory(project=ProjectFactory(root_dir="prj"), path="../other/a.ma"))
