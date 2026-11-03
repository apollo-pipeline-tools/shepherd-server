import pytest
from django.urls import reverse
from rest_framework import status

from files.tests.factories import FileFactory
from productions.tests.factories import CutUnitFactory, ProjectFactory
from tasks.tests.factories import TaskFactory, TaskStatusFactory, VersionFactory
from users.tests.factories import ClientRoleFactory, UserFactory


@pytest.mark.django_db
def test_client_sees_only_publish_master_files_on_allowed_tasks(api_client):
    client_user = UserFactory(role=ClientRoleFactory())
    project = ProjectFactory()
    project.clients.add(client_user)
    allowed_status = TaskStatusFactory(is_client_allowed=True)
    task = TaskFactory(cut_unit=CutUnitFactory(project=project), status=allowed_status)
    version = VersionFactory(task=task)

    publish_file = FileFactory(role="publish", task=task)
    wip_file = FileFactory(role="wip", task=task)
    version.files.set([publish_file, wip_file])

    api_client.force_authenticate(user=client_user)
    response = api_client.get(reverse("file-list"))
    assert response.status_code == status.HTTP_200_OK
    results = response.data.get("results", response.data)
    returned_ids = {f["id"] for f in results}
    assert str(publish_file.id) in returned_ids
    assert str(wip_file.id) not in returned_ids


@pytest.mark.django_db
def test_client_sees_no_files_from_non_client_allowed_task(api_client):
    client_user = UserFactory(role=ClientRoleFactory())
    project = ProjectFactory()
    project.clients.add(client_user)
    blocked_status = TaskStatusFactory(is_client_allowed=False)
    task = TaskFactory(cut_unit=CutUnitFactory(project=project), status=blocked_status)
    version = VersionFactory(task=task)
    publish_file = FileFactory(role="publish", task=task)
    version.files.set([publish_file])

    api_client.force_authenticate(user=client_user)
    response = api_client.get(reverse("file-list"))
    assert response.status_code == status.HTTP_200_OK
    results = response.data.get("results", response.data)
    assert len(results) == 0
