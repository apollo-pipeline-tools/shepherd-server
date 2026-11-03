import pytest
from django.core.exceptions import ValidationError
from django.urls import reverse
from rest_framework import status

from productions.tests.factories import CutUnitFactory, ProjectFactory
from users.tests.factories import AdminRoleFactory, UserFactory

# (child type, parent type or None) -> allowed?
CASES = [
    ("episode", None, True),
    ("episode", "episode", False),
    ("episode", "sequence", False),
    ("episode", "shot", False),
    ("sequence", None, True),
    ("sequence", "episode", True),
    ("sequence", "sequence", False),
    ("sequence", "shot", False),
    ("shot", None, True),
    ("shot", "episode", True),
    ("shot", "sequence", True),
    ("shot", "shot", False),
]


@pytest.fixture
def admin_client(api_client):
    api_client.force_authenticate(user=UserFactory(role=AdminRoleFactory()))
    return api_client


def _post(client, project, type_, parent=None, name="u1"):
    payload = {"project": str(project.id), "type": type_, "name": name}
    if parent is not None:
        payload["parent"] = str(parent.id)
    return client.post(reverse("cutunit-list"), payload)


@pytest.mark.django_db
@pytest.mark.parametrize("child,parent_type,allowed", CASES)
def test_create_hierarchy_via_api(admin_client, child, parent_type, allowed):
    project = ProjectFactory()
    parent = CutUnitFactory(project=project, type=parent_type) if parent_type else None
    resp = _post(admin_client, project, child, parent)
    if allowed:
        assert resp.status_code == status.HTTP_201_CREATED, resp.json()
    else:
        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        assert "parent" in resp.json()


@pytest.mark.django_db
def test_parent_must_be_in_same_project_via_api(admin_client):
    other = CutUnitFactory(type="episode")
    resp = _post(admin_client, ProjectFactory(), "sequence", other)
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert "same project" in resp.json()["parent"][0]


@pytest.mark.django_db
def test_patch_parent_is_validated(admin_client):
    project = ProjectFactory()
    shot = CutUnitFactory(project=project, type="shot")
    other_shot = CutUnitFactory(project=project, type="shot")
    resp = admin_client.patch(
        reverse("cutunit-detail", args=[shot.id]), {"parent": str(other_shot.id)}
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
def test_patch_type_is_validated_against_existing_parent(admin_client):
    project = ProjectFactory()
    seq = CutUnitFactory(project=project, type="sequence")
    shot = CutUnitFactory(project=project, type="shot", parent=seq)
    resp = admin_client.patch(
        reverse("cutunit-detail", args=[seq.id]), {"type": "episode"}
    )
    assert resp.status_code == status.HTTP_200_OK  # no parent, fine
    resp = admin_client.patch(
        reverse("cutunit-detail", args=[shot.id]), {"type": "episode"}
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST


@pytest.mark.django_db
@pytest.mark.parametrize("child,parent_type,allowed", CASES)
def test_model_clean_matches_api(child, parent_type, allowed):
    project = ProjectFactory()
    parent = CutUnitFactory(project=project, type=parent_type) if parent_type else None
    unit = CutUnitFactory.build(project=project, type=child, parent=parent, name="u1")
    if allowed:
        unit.clean()
    else:
        with pytest.raises(ValidationError) as exc:
            unit.clean()
        assert "parent" in exc.value.message_dict


@pytest.mark.django_db
def test_model_clean_rejects_cross_project_parent():
    unit = CutUnitFactory.build(
        project=ProjectFactory(), type="sequence", parent=CutUnitFactory(type="episode")
    )
    with pytest.raises(ValidationError):
        unit.clean()
