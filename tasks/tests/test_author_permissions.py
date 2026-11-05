"""Edit is author-only; delete is author or supervisor. Same rules for comments and commits."""

import pytest
from django.urls import reverse
from rest_framework import status

from productions.tests.factories import CutUnitFactory
from tasks.models import Comment, Commit
from tasks.tests.factories import TaskFactory
from users.tests.factories import RoleFactory, SupervisorRoleFactory, UserFactory


def make_comment(task, author):
    return Comment.objects.create(task=task, text="original", author=author)


def make_commit(task, author):
    return Commit.objects.create(task=task, number=1, person=author)


CASES = {
    "comment": (make_comment, "comment-detail", {"text": "edited"}, Comment),
    "commit": (make_commit, "commit-detail", {"message": "edited"}, Commit),
}


@pytest.fixture(params=sorted(CASES))
def setup(request, api_client):
    make, url_name, payload, model = CASES[request.param]
    task = TaskFactory(cut_unit=CutUnitFactory())
    author = UserFactory(role=RoleFactory())
    other = UserFactory(role=RoleFactory())
    supervisor = UserFactory(role=SupervisorRoleFactory())
    task.cut_unit.project.team.set([author, other, supervisor])
    obj = make(task, author)
    return type("S", (), dict(
        client=api_client, url=reverse(url_name, args=[obj.id]), payload=payload,
        model=model, obj=obj, author=author, other=other, supervisor=supervisor,
    ))


@pytest.mark.django_db
def test_author_can_edit(setup):
    setup.client.force_authenticate(user=setup.author)
    assert setup.client.patch(setup.url, setup.payload).status_code == status.HTTP_200_OK


@pytest.mark.django_db
def test_supervisor_cannot_edit(setup):
    setup.client.force_authenticate(user=setup.supervisor)
    assert setup.client.patch(setup.url, setup.payload).status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_other_staff_cannot_edit(setup):
    setup.client.force_authenticate(user=setup.other)
    assert setup.client.patch(setup.url, setup.payload).status_code == status.HTTP_403_FORBIDDEN


@pytest.mark.django_db
def test_supervisor_can_delete(setup):
    setup.client.force_authenticate(user=setup.supervisor)
    assert setup.client.delete(setup.url).status_code in (status.HTTP_204_NO_CONTENT, status.HTTP_200_OK)


@pytest.mark.django_db
def test_author_can_delete(setup):
    setup.client.force_authenticate(user=setup.author)
    assert setup.client.delete(setup.url).status_code in (status.HTTP_204_NO_CONTENT, status.HTTP_200_OK)


@pytest.mark.django_db
def test_other_staff_cannot_delete(setup):
    setup.client.force_authenticate(user=setup.other)
    assert setup.client.delete(setup.url).status_code == status.HTTP_403_FORBIDDEN
