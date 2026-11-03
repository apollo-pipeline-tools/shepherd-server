import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from rest_framework import status

from productions.models import Project
from productions.tests.factories import (
    AssetFactory,
    AssetTypeFactory,
    CutUnitFactory,
    ProjectFactory,
)
from users.tests.factories import AdminRoleFactory, DepartmentFactory, UserFactory

BAD_NAMES = ["my bush", "../x", "_x", "-x", "con", "CON", "Lpt1", "a/b", "a.b", ""]


@pytest.fixture
def admin_client(api_client):
    api_client.force_authenticate(user=UserFactory(role=AdminRoleFactory()))
    return api_client


def _project_payload(code):
    return {
        "name": "Some Project",
        "code": code,
        "production_type": "film",
        "status": "active",
        "root_dir": "/projects/x",
    }


@pytest.mark.django_db
def test_project_code_stored_and_returned_lowercase(admin_client):
    resp = admin_client.post(reverse("project-list"), _project_payload("Bush"))
    assert resp.status_code == status.HTTP_201_CREATED
    assert resp.data["code"] == "bush"
    assert Project.objects.get(pk=resp.data["id"]).code == "bush"


@pytest.mark.django_db
def test_project_code_uniqueness_is_case_insensitive(admin_client):
    ProjectFactory(code="bush")
    resp = admin_client.post(reverse("project-list"), _project_payload("BUSH"))
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert "code" in resp.json()


@pytest.mark.django_db
@pytest.mark.parametrize("bad", BAD_NAMES)
def test_project_code_rejects_unsafe_names(admin_client, bad):
    resp = admin_client.post(reverse("project-list"), _project_payload(bad))
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert "code" in resp.json()


@pytest.mark.django_db
def test_error_message_names_field_and_allowed_characters(admin_client):
    resp = admin_client.post(reverse("project-list"), _project_payload("my bush"))
    message = resp.json()["code"][0]
    assert message.startswith("code:")
    assert "'_' and '-'" in message


@pytest.mark.django_db
def test_cutunit_name_lowercased_and_validated(admin_client):
    project = ProjectFactory()
    payload = {"project": str(project.id), "type": "shot", "name": "SH0010"}
    resp = admin_client.post(reverse("cutunit-list"), payload)
    assert resp.status_code == status.HTTP_201_CREATED
    assert resp.data["name"] == "sh0010"
    for bad in ("sh 10", "../x", "_x", "con"):
        resp = admin_client.post(reverse("cutunit-list"), {**payload, "name": bad})
        assert resp.status_code == status.HTTP_400_BAD_REQUEST, bad


@pytest.mark.django_db
def test_asset_name_lowercased_and_validated(admin_client):
    project, atype = ProjectFactory(), AssetTypeFactory()
    payload = {"project": str(project.id), "type": str(atype.id), "name": "Bush"}
    resp = admin_client.post(reverse("asset-list"), payload)
    assert resp.status_code == status.HTTP_201_CREATED
    assert resp.data["name"] == "bush"
    for bad in ("my bush", "../x", "_x", "con"):
        resp = admin_client.post(reverse("asset-list"), {**payload, "name": bad})
        assert resp.status_code == status.HTTP_400_BAD_REQUEST, bad


@pytest.mark.django_db
def test_variation_name_lowercased_default_main_and_validated(admin_client):
    asset = AssetFactory()
    resp = admin_client.post(reverse("variation-list"), {"head": str(asset.id)})
    assert resp.status_code == status.HTTP_201_CREATED
    assert resp.data["name"] == "main"
    resp = admin_client.post(
        reverse("variation-list"), {"head": str(asset.id), "name": "Damaged"}
    )
    assert resp.data["name"] == "damaged"
    for bad in ("my var", "../x", "_x", "nul"):
        resp = admin_client.post(
            reverse("variation-list"), {"head": str(asset.id), "name": bad}
        )
        assert resp.status_code == status.HTTP_400_BAD_REQUEST, bad


@pytest.mark.django_db
def test_tasktype_short_name_lowercased_and_validated(admin_client):
    payload = {
        "name": "Modeling",
        "short_name": "MOD",
        "color": "#112233",
        "department": str(DepartmentFactory().id),
        "dcc_tool": "maya",
        "type": "production",
        "rank": 1,
    }
    resp = admin_client.post(reverse("tasktype-list"), payload)
    assert resp.status_code == status.HTTP_201_CREATED, resp.json()
    assert resp.data["short_name"] == "mod"
    assert resp.data["name"] == "Modeling"  # display names are untouched
    for bad in ("m d", "../x", "_x", "com1"):
        resp = admin_client.post(
            reverse("tasktype-list"), {**payload, "short_name": bad}
        )
        assert resp.status_code == status.HTTP_400_BAD_REQUEST, bad


@pytest.mark.django_db
def test_model_save_lowercases_and_strips_and_updates_instance():
    asset = AssetFactory(name="  Bush ")
    assert asset.name == "bush"
    asset.refresh_from_db()
    assert asset.name == "bush"


@pytest.mark.django_db
def test_model_full_clean_rejects_unsafe_names():
    unit = CutUnitFactory.build(name="my shot")
    with pytest.raises(ValidationError) as exc:
        unit.full_clean(exclude=["project"])
    assert "name" in exc.value.message_dict
    unit = CutUnitFactory.build(name="Con")
    with pytest.raises(ValidationError):
        unit.full_clean(exclude=["project"])


@pytest.mark.django_db
def test_name_filter_is_exact_and_not_case_normalised(admin_client):
    """?name= is not a declared filter on any viewset today, so it is ignored."""
    CutUnitFactory(name="bush")
    resp = admin_client.get(reverse("cutunit-list"), {"name": "Bush"})
    assert resp.status_code == status.HTTP_200_OK
    # documents current behaviour: unknown query params don't filter
    assert resp.data["count"] == 1
