"""Client visibility of variations and scoping of parent ids in the productions serializers."""

import pytest
from django.urls import reverse
from rest_framework import status

from productions.tests.factories import (
    AssetFactory,
    AssetTypeFactory,
    CutUnitFactory,
    ProjectFactory,
    VariationFactory,
)
from users.tests.factories import (
    AdminRoleFactory,
    ClientRoleFactory,
    RoleFactory,
    SupervisorRoleFactory,
    UserFactory,
)


def as_client_of(api_client, project):
    user = UserFactory(role=ClientRoleFactory())
    project.clients.add(user)
    api_client.force_authenticate(user=user)
    return user


def as_supervisor_on(api_client, *projects):
    user = UserFactory(role=SupervisorRoleFactory())
    for p in projects:
        p.team.add(user)
    api_client.force_authenticate(user=user)
    return user


# --- client visibility of variations ---


@pytest.mark.django_db
def test_client_reads_variation_in_own_project(api_client):
    var = VariationFactory()
    as_client_of(api_client, var.head.project)
    r = api_client.get(reverse("variation-detail", args=[var.id]))
    assert r.status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_client_variation_in_other_project_404(api_client):
    var = VariationFactory()
    as_client_of(api_client, ProjectFactory())
    r = api_client.get(reverse("variation-detail", args=[var.id]))
    assert r.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.django_db
def test_client_variation_list_only_own_projects(api_client):
    mine, other = VariationFactory(), VariationFactory()
    as_client_of(api_client, mine.head.project)
    r = api_client.get(reverse("variation-list"))
    ids = {v["id"] for v in r.json()["results"]}
    assert ids == {str(mine.id)}


@pytest.mark.django_db
def test_client_cannot_write_variation_or_read_films(api_client):
    var = VariationFactory()
    as_client_of(api_client, var.head.project)
    assert api_client.post(
        reverse("variation-list"), {"head": str(var.head.id), "name": "alt"}
    ).status_code == status.HTTP_403_FORBIDDEN
    assert api_client.patch(
        reverse("variation-detail", args=[var.id]), {"name": "x"}
    ).status_code == status.HTTP_403_FORBIDDEN
    assert api_client.delete(reverse("variation-detail", args=[var.id])).status_code == 403
    assert api_client.get(reverse("variation-films", args=[var.id])).status_code == 403


# --- parent ids scoped in the serializers (out of scope -> same 400 as missing) ---


def cutunit_payload(project, **extra):
    return {"project": str(project.id), "name": "sh0100", "type": "shot",
            "start_frame": 1001, "end_frame": 1100, **extra}


@pytest.mark.django_db
def test_cutunit_create_in_own_project_201(api_client):
    project = ProjectFactory()
    as_supervisor_on(api_client, project)
    r = api_client.post(reverse("cutunit-list"), cutunit_payload(project))
    assert r.status_code == status.HTTP_201_CREATED, r.json()


@pytest.mark.django_db
def test_cutunit_create_in_out_of_scope_project_400(api_client):
    mine, other = ProjectFactory(), ProjectFactory()
    as_supervisor_on(api_client, mine)
    r = api_client.post(reverse("cutunit-list"), cutunit_payload(other))
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert "project" in r.json()


@pytest.mark.django_db
def test_cutunit_parent_out_of_scope_400(api_client):
    mine, other = ProjectFactory(), ProjectFactory()
    foreign = CutUnitFactory(project=other, type="sequence", name="sq01")
    as_supervisor_on(api_client, mine)
    r = api_client.post(
        reverse("cutunit-list"), cutunit_payload(mine, parent=str(foreign.id))
    )
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert "parent" in r.json()


@pytest.mark.django_db
def test_admin_not_on_team_can_create_cutunit(api_client):
    project = ProjectFactory()
    api_client.force_authenticate(user=UserFactory(role=AdminRoleFactory()))
    r = api_client.post(reverse("cutunit-list"), cutunit_payload(project))
    assert r.status_code == status.HTTP_201_CREATED, r.json()


def asset_payload(project, **extra):
    return {"project": str(project.id), "name": "hero", "type": str(AssetTypeFactory().id), **extra}


@pytest.mark.django_db
def test_asset_create_in_out_of_scope_project_400(api_client):
    mine, other = ProjectFactory(), ProjectFactory()
    as_supervisor_on(api_client, mine)
    r = api_client.post(reverse("asset-list"), asset_payload(other))
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert "project" in r.json()


@pytest.mark.django_db
def test_asset_parent_out_of_scope_400(api_client):
    mine, other = ProjectFactory(), ProjectFactory()
    foreign = AssetFactory(project=other)
    as_supervisor_on(api_client, mine)
    r = api_client.post(reverse("asset-list"), asset_payload(mine, parent=str(foreign.id)))
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert "parent" in r.json()


@pytest.mark.django_db
def test_asset_create_in_own_project_201(api_client):
    project = ProjectFactory()
    as_supervisor_on(api_client, project)
    r = api_client.post(reverse("asset-list"), asset_payload(project))
    assert r.status_code == status.HTTP_201_CREATED, r.json()


@pytest.mark.django_db
def test_variation_head_out_of_scope_400(api_client):
    mine, other = ProjectFactory(), ProjectFactory()
    foreign = AssetFactory(project=other)
    as_supervisor_on(api_client, mine)
    r = api_client.post(reverse("variation-list"), {"head": str(foreign.id), "name": "alt"})
    assert r.status_code == status.HTTP_400_BAD_REQUEST
    assert "head" in r.json()
    assert not foreign.variations.filter(name="alt").exists()


@pytest.mark.django_db
def test_variation_head_in_scope_201(api_client):
    head = AssetFactory()
    as_supervisor_on(api_client, head.project)
    r = api_client.post(reverse("variation-list"), {"head": str(head.id), "name": "alt"})
    assert r.status_code == status.HTTP_201_CREATED, r.json()


# --- variation films ---


@pytest.mark.django_db
def test_films_post_supervisor_in_scope_201(api_client):
    var = VariationFactory()
    cut = CutUnitFactory(project=var.head.project)
    as_supervisor_on(api_client, var.head.project)
    r = api_client.post(reverse("variation-films", args=[var.id]), {"cut_unit_id": str(cut.id)})
    assert r.status_code == status.HTTP_201_CREATED, r.json()
    assert cut in var.cuts.all()


@pytest.mark.django_db
def test_films_post_out_of_scope_cutunit_404(api_client):
    var = VariationFactory()
    foreign = CutUnitFactory()
    as_supervisor_on(api_client, var.head.project)
    r = api_client.post(reverse("variation-films", args=[var.id]), {"cut_unit_id": str(foreign.id)})
    assert r.status_code == status.HTTP_404_NOT_FOUND
    assert not var.cuts.exists()


@pytest.mark.django_db
def test_films_post_plain_staff_403(api_client):
    var = VariationFactory()
    cut = CutUnitFactory(project=var.head.project)
    user = UserFactory(role=RoleFactory())
    var.head.project.team.add(user)
    api_client.force_authenticate(user=user)
    r = api_client.post(reverse("variation-films", args=[var.id]), {"cut_unit_id": str(cut.id)})
    assert r.status_code == status.HTTP_403_FORBIDDEN
