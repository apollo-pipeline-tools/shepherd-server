import pytest
from django.urls import reverse
from rest_framework import status

from users.tests.factories import UserFactory, AdminRoleFactory, RoleFactory
from productions.tests.factories import (
    ProjectFactory,
    AssetTypeFactory,
    AssetFactory,
    CutUnitFactory,
    VariationFactory,
)
from tasks.tests.factories import TaskFactory, VersionFactory
from files.tests.factories import FileFactory


@pytest.mark.django_db
def test_project_create_requires_admin(api_client):
    user = UserFactory(role=None)
    api_client.force_authenticate(user=user)
    response = api_client.post(
        reverse("project-list"),
        {
            "name": "New Project",
            "code": "NEW1",
            "production_type": "film",
            "status": "planning",
            "root_dir": "new",
        },
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_project_list_open_for_admin(api_client):
    ProjectFactory()
    user = UserFactory(role=AdminRoleFactory())
    api_client.force_authenticate(user=user)
    response = api_client.get(reverse("project-list"))

    assert response.status_code == status.HTTP_200_OK
    assert response.data["count"] == 1


@pytest.mark.django_db
def test_project_list_open_fail_for_any_user_not_in_the_team(api_client):
    ProjectFactory()
    user = UserFactory(role=None)
    api_client.force_authenticate(user=user)
    response = api_client.get(reverse("project-list"))
    assert response.status_code == status.HTTP_200_OK
    assert not response.data["results"]


@pytest.mark.django_db
def test_cutunit_rename_without_published_files_succeeds(api_client):
    admin = UserFactory(role=AdminRoleFactory())
    cut_unit = CutUnitFactory(name="sh0100")
    api_client.force_authenticate(user=admin)

    response = api_client.patch(
        reverse("cutunit-detail", args=[cut_unit.id]), {"name": "sh0200"}
    )
    assert response.status_code == status.HTTP_200_OK
    cut_unit.refresh_from_db()
    assert cut_unit.name == "sh0200"


@pytest.mark.django_db
def test_cutunit_rename_with_published_files_returns_409(api_client):
    admin = UserFactory(role=AdminRoleFactory())
    cut_unit = CutUnitFactory(name="sh0100")
    task = TaskFactory(cut_unit=cut_unit)
    version = VersionFactory(task=task)
    version.files.set([FileFactory(role="publish", task=task)])
    api_client.force_authenticate(user=admin)

    response = api_client.patch(
        reverse("cutunit-detail", args=[cut_unit.id]), {"name": "sh0200"}
    )
    assert response.status_code == status.HTTP_409_CONFLICT
    cut_unit.refresh_from_db()
    assert cut_unit.name == "sh0100"


@pytest.mark.django_db
def test_cutunit_rename_with_confirm_flag_succeeds_despite_published_files(api_client):
    admin = UserFactory(role=AdminRoleFactory())
    cut_unit = CutUnitFactory(name="sh0100")
    task = TaskFactory(cut_unit=cut_unit)
    version = VersionFactory(task=task)
    version.files.set([FileFactory(role="publish", task=task)])
    api_client.force_authenticate(user=admin)

    response = api_client.patch(
        reverse("cutunit-detail", args=[cut_unit.id]),
        {"name": "sh0200", "confirm_rename": True},
    )
    assert response.status_code == status.HTTP_200_OK
    cut_unit.refresh_from_db()
    assert cut_unit.name == "sh0200"


@pytest.mark.django_db
def test_cutunit_create_requires_supervisor(api_client):
    user = UserFactory(role=RoleFactory())
    cut_unit = CutUnitFactory(name="sh0100")
    project = ProjectFactory()
    api_client.force_authenticate(user=user)

    response = api_client.post(
        reverse("cutunit-list"),
        {
            "project": str(project.id),
            "name": "sh0300",
            "type": "shot",
            "start_frame": 1001,
            "end_frame": 1050,
        },
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_asset_sequence_auto_increments_on_same_name(api_client):
    admin = UserFactory(role=AdminRoleFactory())
    project = ProjectFactory()
    asset_type = AssetTypeFactory()
    api_client.force_authenticate(user=admin)

    first = api_client.post(
        reverse("asset-list"),
        {
            "project": str(project.id),
            "name": "potato",
            "type": str(asset_type.id),
        },
    )
    second = api_client.post(
        reverse("asset-list"),
        {
            "project": str(project.id),
            "name": "potato",
            "type": str(asset_type.id),
        },
    )

    assert first.data["sequence"] == 1
    assert second.data["sequence"] == 2


@pytest.mark.django_db
def test_variation_number_auto_increments_per_asset(api_client):
    admin = UserFactory(role=AdminRoleFactory())
    asset = AssetFactory()
    api_client.force_authenticate(user=admin)

    first = api_client.post(
        reverse("variation-list"), {"head": str(asset.id), "name": "main"}
    )
    second = api_client.post(
        reverse("variation-list"), {"head": str(asset.id), "name": "damaged"}
    )

    assert first.data["number"] == 1
    assert second.data["number"] == 2


@pytest.mark.django_db
def test_variation_filter_by_asset_query_param(api_client):
    asset_a = AssetFactory()
    asset_b = AssetFactory()
    var_a = VariationFactory(head=asset_a)
    VariationFactory(head=asset_b)
    admin = UserFactory(role=AdminRoleFactory())
    api_client.force_authenticate(user=admin)

    response = api_client.get(
        reverse("variation-list"), {"asset": str(asset_a.id)}
    )
    assert response.status_code == status.HTTP_200_OK
    # NOTE: assumes an unpaginated list response (plain list, no "results"
    # wrapper) -- REST_FRAMEWORK has no DEFAULT_PAGINATION_CLASS configured
    # anywhere in this project despite api.md documenting page-number
    # pagination as a convention. If pagination gets added later, this
    # assertion needs response.data["results"] instead.
    print(response.json())
    returned_ids = {item["id"] for item in response.json()["results"]}
    assert str(var_a.id) in returned_ids


# --- Project team management ---


@pytest.mark.django_db
def test_project_team_add_requires_admin(api_client):
    project = ProjectFactory()
    user = UserFactory(role=None)
    project.team.add(user)  # in scope, so the admin-only POST branch is what refuses
    target = UserFactory()
    api_client.force_authenticate(user=user)

    response = api_client.post(
        reverse("project-team", args=[project.id]), {"user_id": str(target.id)}
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_project_team_remove_requires_admin(api_client):
    project = ProjectFactory()
    member = UserFactory()
    project.team.add(member)
    user = UserFactory(role=None)
    api_client.force_authenticate(user=user)

    response = api_client.delete(
        reverse(
            "project-remove-team-member",
            kwargs={"pk": project.id, "user_id": member.id},
        )
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_project_team_get_lists_members(api_client):
    project = ProjectFactory()
    member = UserFactory()
    project.team.add(member)
    user = UserFactory(role=AdminRoleFactory())
    api_client.force_authenticate(user=user)

    response = api_client.get(reverse("project-team", args=[project.id]))
    assert response.status_code == status.HTTP_200_OK
    returned_ids = {item["id"] for item in response.data}
    assert str(member.id) in returned_ids
