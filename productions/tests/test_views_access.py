import pytest
from django.urls import reverse
from rest_framework import status

from productions.tests.factories import ProjectFactory
from users.tests.factories import ClientRoleFactory, UserFactory


@pytest.mark.django_db
def test_client_can_see_own_project_via_api(api_client):
    client_user = UserFactory(role=ClientRoleFactory())
    project = ProjectFactory()
    project.clients.add(client_user)
    api_client.force_authenticate(user=client_user) 

    response = api_client.get(reverse("project-detail", args=[project.id]))
    assert response.status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_client_cannot_retrieve_other_project_via_api(api_client):
    client_user = UserFactory(role=ClientRoleFactory())
    other_project = ProjectFactory()  # client not attached
    api_client.force_authenticate(user=client_user)

    response = api_client.get(reverse("project-detail", args=[other_project.id]))
    # 404, not 403 -- existence isn't revealed to someone not scoped to see it
    assert response.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.django_db
def test_client_sees_no_projects_when_none_attached(api_client):
    client_user = UserFactory(role=ClientRoleFactory())
    ProjectFactory()
    api_client.force_authenticate(user=client_user)

    response = api_client.get(reverse("project-list"))
    assert response.status_code == status.HTTP_200_OK
    results = response.data.get("results", response.data)
    assert len(results) == 0
