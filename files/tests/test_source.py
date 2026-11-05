"""File.source: the file a file was created from, for every role."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework import status

from files.models import File
from files.tests.test_wip import (  # noqa: F401  (fixtures)
    _sha,
    api_wip,
    client,
    commits,
    env,
    five_commits,
    run_prune,
    wip,
)
from tasks.services import finalize_publish
from tasks.tests.scenarios import shot_version
from users.tests.factories import ClientRoleFactory, UserFactory


def post(client, env, content, *, filename="scene.ma", **fields):
    data = {
        "file_type_name": "ma", "hash": _sha(content),
        "file": SimpleUploadedFile(filename, content), **fields,
    }
    with env.capture(execute=True):
        return client.post(reverse("file-upload"), data, format="multipart")


def a_scene(env, content=b"the scene that was open", suffix="open"):
    """Some existing file to be a source: a resource file on the task."""
    from files.services import upload_file

    with env.capture(execute=True):
        return upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", content), version=env.v1,
            role="resource", file_type_name="ma", declared_hash=_sha(content),
            user=env.user, suffix=suffix,
        )[0]


@pytest.mark.django_db
def test_wip_publish_chain_records_where_each_file_came_from(client, env):
    scene = a_scene(env)
    (commit,) = commits(env, 1)
    saved = api_wip(client, env, b"wip bytes", commit_id=str(commit.id), source_file_id=str(scene.id))
    assert saved.status_code == 201, saved.json()
    wip_file = File.objects.get(pk=saved.json()["id"])
    assert wip_file.source == scene

    published = post(
        client, env, b"publish bytes", role="publish",
        version_id=str(env.v1.id), source_file_id=str(wip_file.id),
    )
    assert published.status_code == 201, published.json()
    publish_file = File.objects.get(pk=published.json()["id"])
    assert publish_file.source == wip_file
    assert published.json()["source"] == str(wip_file.id)

    with env.capture(execute=True):
        finalize_publish(env.v1, [publish_file.id], commit_id=commit.id)
    master = File.objects.get(task=env.task, role="master")
    assert master.source == publish_file  # the server sets this one


@pytest.mark.django_db
def test_one_file_can_be_the_source_of_many(client, env):
    scene = a_scene(env)
    c1, c2 = commits(env, 2)
    for c in (c1, c2):
        assert api_wip(client, env, f"bytes {c.number}".encode(), commit_id=str(c.id),
                       source_file_id=str(scene.id)).status_code == 201
    assert scene.derived.count() == 2
    listed = client.get(reverse("file-list"), {"source": str(scene.id)}).json()["results"]
    assert {f["role"] for f in listed} == {"wip"} and len(listed) == 2


@pytest.mark.django_db
def test_source_is_optional(client, env):
    (commit,) = commits(env, 1)
    response = api_wip(client, env, b"x", commit_id=str(commit.id))
    assert response.status_code == 201 and response.json()["source"] is None


@pytest.mark.django_db
def test_source_must_exist_be_active_and_be_in_the_same_project(client, env):
    scene = a_scene(env)
    (commit,) = commits(env, 1)
    unknown = api_wip(client, env, b"x", commit_id=str(commit.id),
                      source_file_id="11111111-1111-1111-1111-111111111111")
    assert unknown.status_code == 404

    other = shot_version(project_code="other", root_dir=str(env.root) + "-other")
    other.task.project.team.add(env.user)
    (other_commit,) = commits(env, 1, task=other.task)
    foreign_scene = File.objects.create(
        name="s.ma", path="a/s.ma", project=other.task.project, task=other.task,
        role="resource", hash="h", type=scene.type, upload_status="uploaded",
    )
    cross = api_wip(client, env, b"x", commit_id=str(commit.id), source_file_id=str(foreign_scene.id))
    assert cross.status_code == 400

    scene.soft_delete()
    gone = api_wip(client, env, b"x", commit_id=str(commit.id), source_file_id=str(scene.id))
    assert gone.status_code == 404  # soft-deleted files are not looked up at all
    assert not File.objects.filter(role="wip").exists()


@pytest.mark.django_db
def test_source_in_a_project_the_user_is_not_on_is_404(client, env):
    other = shot_version(project_code="other", root_dir=str(env.root) + "-other")
    hidden = File.objects.create(
        name="s.ma", path="a/s.ma", project=other.task.project, task=other.task,
        role="resource", hash="h", type=a_scene(env).type, upload_status="uploaded",
    )
    (commit,) = commits(env, 1)
    response = api_wip(client, env, b"x", commit_id=str(commit.id), source_file_id=str(hidden.id))
    assert response.status_code == 404


@pytest.mark.django_db
def test_reexport_updates_the_source_only_when_one_is_given_and_refuses_cycles(client, env):
    s1, s2 = a_scene(env, b"scene one", "one"), a_scene(env, b"scene two", "two")
    fields = dict(role="export", task_id=str(env.task.id), export_name="camera")
    first = post(client, env, b"cam v1", source_file_id=str(s1.id), **fields)
    assert first.status_code == 201
    exp = File.objects.get(pk=first.json()["id"])
    assert exp.source == s1

    post(client, env, b"cam v2", **fields)  # no source given: origin stays
    exp.refresh_from_db()
    assert exp.source == s1

    post(client, env, b"cam v3", source_file_id=str(s2.id), **fields)  # another scene
    exp.refresh_from_db()
    assert exp.source == s2

    # something made from the export cannot become the export's own origin
    child = post(client, env, b"child", role="resource", version_id=str(env.v1.id),
                 suffix="child", source_file_id=str(exp.id))
    assert child.status_code == 201
    cycle = post(client, env, b"cam v4", source_file_id=child.json()["id"], **fields)
    assert cycle.status_code == status.HTTP_400_BAD_REQUEST
    exp.refresh_from_db()
    assert exp.source == s2 and exp.hash == _sha(b"cam v3")


@pytest.mark.django_db
def test_commit_exposes_the_file_it_was_saved_from(client, env):
    scene = a_scene(env)
    c1, c2 = commits(env, 2)
    api_wip(client, env, b"w1", commit_id=str(c1.id), source_file_id=str(scene.id))
    api_wip(client, env, b"w2", commit_id=str(c2.id))
    rows = {r["number"]: r for r in client.get(reverse("commit-list")).json()["results"]}
    assert rows[1]["saved_from"] == str(scene.id)
    assert rows[2]["saved_from"] is None
    detail = client.get(reverse("commit-detail", args=[c1.id])).json()
    assert detail["saved_from"] == str(scene.id)


@pytest.mark.django_db
def test_source_survives_the_source_wip_file_being_pruned(client, env):
    cs, files = five_commits(env)  # commit 2 is linked to v1, so 1 and 3 get pruned
    published = post(
        client, env, b"pub", role="publish", version_id=str(env.v1.id),
        source_file_id=str(files[0].id),
    )
    assert published.status_code == 201
    run_prune("--keep", "2")
    assert File.objects.get(pk=files[0].pk).deleted_at is not None
    publish_file = File.objects.get(pk=published.json()["id"])
    assert publish_file.source_id == files[0].id  # provenance row is still there


def as_client(api_client, env):
    env.task.status.is_client_allowed = True
    env.task.status.save()
    client_user = UserFactory(role=ClientRoleFactory())
    env.task.project.clients.add(client_user)
    api_client.force_authenticate(user=client_user)
    return api_client


def published(env, source):
    from files.services import upload_file

    with env.capture(execute=True):
        pub = upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", b"pub"), version=env.v1,
            role="publish", file_type_name="ma", declared_hash=_sha(b"pub"),
            user=env.user, source=source,
        )[0]
    with env.capture(execute=True):
        finalize_publish(env.v1, [pub.id])
    return pub


@pytest.mark.django_db
def test_client_sees_the_masters_source(api_client, env):
    pub = published(env, None)
    master = File.objects.get(task=env.task, role="master")
    as_client(api_client, env)
    detail = api_client.get(reverse("file-detail", args=[master.id])).json()
    assert detail["source"] == str(pub.id)  # a publish file: visible to clients


@pytest.mark.django_db
def test_client_gets_null_source_when_it_is_not_a_publish_or_master(api_client, env):
    (commit,) = commits(env, 1)
    w = wip(env, commit)
    pub = published(env, w)
    assert File.objects.get(pk=pub.pk).source_id == w.id
    as_client(api_client, env)
    rows = {r["role"]: r for r in api_client.get(reverse("file-list")).json()["results"]}
    assert set(rows) == {"publish", "master"}
    assert rows["publish"]["source"] is None  # the source is a staff-only wip file
    assert rows["master"]["source"] == str(pub.id)
