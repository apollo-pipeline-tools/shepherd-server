"""Annotations and LinkFiles: project scoping; annotation edit/delete ownership."""

import pytest
from django.urls import reverse
from rest_framework import status

from files.models import Annotation, LinkFile
from files.tests.factories import FileFactory
from users.tests.factories import ClientRoleFactory, SupervisorRoleFactory, UserFactory


@pytest.fixture
def s(api_client):
    f = FileFactory()
    project = f.project
    author, other = UserFactory(), UserFactory()
    supervisor = UserFactory(role=SupervisorRoleFactory())
    project.team.add(author, other, supervisor)
    outsider = UserFactory()
    note = Annotation.objects.create(file=f, annotations={"a": 1}, author=author)
    return type("S", (), dict(
        c=api_client, file=f, project=project, author=author, other=other,
        supervisor=supervisor, outsider=outsider, note=note,
        url=reverse("annotation-detail", args=[note.id]),
    ))


def login(s, user):
    s.c.force_authenticate(user=user)


# ---------------- annotations ----------------


@pytest.mark.django_db
def test_any_staff_in_the_project_can_view_and_create(s):
    login(s, s.other)
    assert s.c.get(s.url).status_code == 200
    assert [r["id"] for r in s.c.get(reverse("annotation-list")).json()["results"]] == [str(s.note.id)]
    created = s.c.post(reverse("annotation-list"), {"file": str(s.file.id), "annotations": {"b": 2}})
    assert created.status_code == status.HTTP_201_CREATED
    assert created.json()["author"] == str(s.other.id)  # taken from the request, not the body
    forged = s.c.post(
        reverse("annotation-list"),
        {"file": str(s.file.id), "annotations": {}, "author": s.author.id},
    )
    assert forged.json()["author"] == str(s.other.id)


@pytest.mark.django_db
def test_staff_outside_the_project_see_nothing_and_cannot_annotate(s):
    login(s, s.outsider)
    assert s.c.get(reverse("annotation-list")).json()["results"] == []
    assert s.c.get(s.url).status_code == 404
    assert s.c.patch(s.url, {"annotations": {}}).status_code == 404
    assert s.c.delete(s.url).status_code == 404
    out = s.c.post(reverse("annotation-list"), {"file": str(s.file.id), "annotations": {}})
    assert out.status_code == 400  # same error as an unknown file id
    assert Annotation.objects.count() == 1


@pytest.mark.django_db
def test_clients_are_denied(s):
    client_user = UserFactory(role=ClientRoleFactory())
    s.project.clients.add(client_user)
    login(s, client_user)
    assert s.c.get(reverse("annotation-list")).status_code == 403
    assert s.c.get(s.url).status_code == 403


@pytest.mark.django_db
def test_only_the_author_can_edit(s):
    login(s, s.author)
    assert s.c.patch(s.url, {"annotations": {"a": 2}}).status_code == 200
    assert Annotation.objects.get(pk=s.note.pk).annotations == {"a": 2}
    for user in (s.supervisor, s.other):
        login(s, user)
        assert s.c.patch(s.url, {"annotations": {"a": 3}}).status_code == 403
    assert Annotation.objects.get(pk=s.note.pk).annotations == {"a": 2}


@pytest.mark.django_db
def test_the_file_cannot_change_after_create(s):
    login(s, s.author)
    other_file = FileFactory(project=s.project, task=s.file.task)
    s.c.patch(s.url, {"file": str(other_file.id)})
    assert Annotation.objects.get(pk=s.note.pk).file_id == s.file.id


@pytest.mark.django_db
def test_delete_is_author_or_supervisor(s):
    login(s, s.other)
    assert s.c.delete(s.url).status_code == 403
    login(s, s.supervisor)
    assert s.c.delete(s.url).status_code == 204
    again = Annotation.objects.create(file=s.file, annotations={}, author=s.author)
    login(s, s.author)
    assert s.c.delete(reverse("annotation-detail", args=[again.id])).status_code == 204


# ---------------- link files ----------------


@pytest.mark.django_db
def test_link_files_are_scoped_to_the_project(s):
    target = FileFactory(project=s.project, task=s.file.task)
    link = LinkFile.objects.create(source=s.file, target=target)
    url = reverse("linkfile-detail", args=[link.id])

    login(s, s.other)
    assert s.c.get(url).status_code == 200
    created = s.c.post(
        reverse("linkfile-list"),
        {"source": str(target.id), "target": str(s.file.id)},
    )
    assert created.status_code == 201

    login(s, s.outsider)
    assert s.c.get(reverse("linkfile-list")).json()["results"] == []
    assert s.c.get(url).status_code == 404
    assert s.c.delete(url).status_code == 404
    foreign = s.c.post(
        reverse("linkfile-list"),
        {"source": str(s.file.id), "target": str(target.id)},
    )
    assert foreign.status_code == 400
