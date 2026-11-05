"""?task=, ?cut_unit= and ?asset_variation= on /files/."""

import pytest
from django.urls import reverse

from files.tests.factories import FileFactory
from productions.tests.factories import AssetFactory, CutUnitFactory, ProjectFactory, VariationFactory
from tasks.tests.factories import TaskFactory
from users.tests.factories import UserFactory


@pytest.fixture
def scene(api_client):
    project = ProjectFactory()
    user = UserFactory()
    project.team.add(user)
    api_client.force_authenticate(user=user)
    shot = CutUnitFactory(project=project)
    variation = VariationFactory(head=AssetFactory(project=project))
    shot_task = TaskFactory(cut_unit=shot)
    other_shot_task = TaskFactory(cut_unit=CutUnitFactory(project=project))
    asset_task = TaskFactory(asset_variation=variation)
    return type("S", (), dict(
        client=api_client, shot=shot, variation=variation,
        shot_task=shot_task, other_shot_task=other_shot_task, asset_task=asset_task,
        shot_file=FileFactory(task=shot_task, project=project),
        shot_file2=FileFactory(task=shot_task, project=project),
        other_file=FileFactory(task=other_shot_task, project=project),
        asset_file=FileFactory(task=asset_task, project=project),
    ))


def ids(response):
    assert response.status_code == 200
    return {r["id"] for r in response.json()["results"]}


@pytest.mark.django_db
def test_filter_by_task(scene):
    got = ids(scene.client.get(reverse("file-list"), {"task": str(scene.shot_task.id)}))
    assert got == {str(scene.shot_file.id), str(scene.shot_file2.id)}


@pytest.mark.django_db
def test_filter_by_cut_unit(scene):
    got = ids(scene.client.get(reverse("file-list"), {"cut_unit": str(scene.shot.id)}))
    assert got == {str(scene.shot_file.id), str(scene.shot_file2.id)}


@pytest.mark.django_db
def test_filter_by_asset_variation(scene):
    got = ids(scene.client.get(reverse("file-list"), {"asset_variation": str(scene.variation.id)}))
    assert got == {str(scene.asset_file.id)}


@pytest.mark.django_db
def test_filters_combine_with_existing_ones(scene):
    scene.shot_file2.__class__.objects.filter(pk=scene.shot_file2.pk).update(role="export")
    got = ids(scene.client.get(reverse("file-list"), {"task": str(scene.shot_task.id), "role": "export"}))
    assert got == {str(scene.shot_file2.id)}


@pytest.mark.django_db
def test_a_filter_never_widens_access(api_client, scene):
    # a staff user outside the project filtering by a visible task id still sees nothing
    outsider = UserFactory()
    api_client.force_authenticate(user=outsider)
    assert ids(api_client.get(reverse("file-list"), {"task": str(scene.shot_task.id)})) == set()


@pytest.mark.django_db
def test_a_malformed_id_is_400(scene):
    assert scene.client.get(reverse("file-list"), {"task": "nope"}).status_code == 400
