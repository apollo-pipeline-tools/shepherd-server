"""Commit.files (M2M, mirroring Version.files): what a commit holds, finalize linking
its previews, pruning, and deleting commits."""

import os

import pytest
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from rest_framework import status

import files.services
from files.models import File, FileType
from files.services import PathConflictError, upload_file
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
from tasks.models import Commit
from tasks.services import finalize_publish, reserve_commit
from tasks.tests.factories import VersionFactory
from tasks.tests.scenarios import shot_version
from users.tests.factories import SupervisorRoleFactory, UserFactory


@pytest.fixture(autouse=True)
def _types(db):
    for name, ext in (("png", "png"),):
        FileType.objects.get_or_create(name=name, defaults={"extensions": [ext], "package": False})


def preview(env, commit, content=b"frame", suffix="a"):
    with env.capture(execute=True):
        return upload_file(
            uploaded_file=SimpleUploadedFile("frame.png", content), commit=commit,
            role="preview", file_type_name="png", declared_hash=_sha(content),
            user=env.user, suffix=suffix,
        )[0]


def export(env, content=b"cam", *, commit=None, version=None):
    with env.capture(execute=True):
        return upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", content), task=env.task,
            commit=commit, version=version, role="export", file_type_name="ma",
            declared_hash=_sha(content), user=env.user, export_name="camera",
        )[0]


def publish_file(env, version, content=b"published"):
    with env.capture(execute=True):
        return upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", content), version=version,
            role="publish", file_type_name="ma", declared_hash=_sha(content), user=env.user,
        )[0]


def staged_and_produced(env, settings):
    """Every regular file on disk under staging and the project root."""
    roots = [settings.FILE_STAGING_ROOT, str(env.root)]
    return sorted(
        os.path.join(d, f) for r in roots for d, _, names in os.walk(r) for f in names
    )


# ---------------- what a commit holds ----------------


@pytest.mark.django_db
def test_commit_with_wip_export_and_preview_links_all_three(env):
    (commit,) = commits(env, 1)
    w, e, p = wip(env, commit), export(env, commit=commit), preview(env, commit)
    assert set(commit.files.all()) == {w, e, p}
    assert {f.role for f in commit.files.all()} == {"wip", "export", "preview"}
    # previews are named with the commit number via the existing prv rule
    assert p.path == "film/sh010/anm/prv/prj_sh010_anm_prv_v001_a.png"


@pytest.mark.django_db
def test_second_wip_on_a_commit_is_409_wip_exists_and_changes_nothing(client, env, settings):
    (commit,) = commits(env, 1)
    first = api_wip(client, env, b"one", commit_id=str(commit.id), suffix="a")
    before = staged_and_produced(env, settings)
    second = api_wip(client, env, b"two", commit_id=str(commit.id), suffix="b")
    assert second.status_code == status.HTTP_409_CONFLICT
    assert second.json()["code"] == "wip_exists"
    assert second.json()["existing_file"] == first.json()["id"]
    assert commit.files.filter(role="wip").count() == 1
    assert staged_and_produced(env, settings) == before  # the losing upload's bytes are gone


@pytest.mark.django_db
def test_same_hash_wip_reupload_returns_the_file_with_200(client, env):
    (commit,) = commits(env, 1)
    first = api_wip(client, env, b"one", commit_id=str(commit.id))
    again = api_wip(client, env, b"one", commit_id=str(commit.id))
    assert first.status_code == 201 and again.status_code == 200
    assert again.json()["id"] == first.json()["id"]
    assert commit.files.count() == 1


@pytest.mark.django_db
def test_identical_wip_that_wins_the_race_is_deduped_not_409(env, monkeypatch):
    """The pre-check misses (as if two identical uploads ran at once); the check under
    the commit lock must return the winner, not wip_exists."""
    (commit,) = commits(env, 1)
    winner = wip(env, commit, b"same")
    real = files.services._active_files_at
    calls = {"n": 0}

    def blind_first_time(project, path):
        calls["n"] += 1
        return File.objects.none() if calls["n"] == 1 else real(project, path)

    monkeypatch.setattr("files.services._active_files_at", blind_first_time)
    with env.capture(execute=True):
        got, outcome = upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", b"same"), commit=commit,
            role="wip", file_type_name="ma", declared_hash=_sha(b"same"), user=env.user,
        )
    assert got.id == winner.id and outcome == "unchanged"
    assert commit.files.count() == 1


@pytest.mark.django_db
def test_preview_with_a_version_id_is_400(client, env):
    response = client.post(
        reverse("file-upload"),
        {
            "role": "preview", "file_type_name": "png", "hash": _sha(b"x"),
            "version_id": str(env.v1.id), "file": SimpleUploadedFile("f.png", b"x"),
        },
        format="multipart",
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert File.objects.filter(role="preview").count() == 0
    # the service refuses it too
    with pytest.raises(ValidationError):
        upload_file(
            uploaded_file=SimpleUploadedFile("f.png", b"x"), version=env.v1, role="preview",
            file_type_name="png", declared_hash=_sha(b"x"), user=env.user,
        )


@pytest.mark.django_db
def test_export_takes_a_version_or_a_commit_not_both(client, env):
    (commit,) = commits(env, 1)
    both = client.post(
        reverse("file-upload"),
        {
            "role": "export", "task_id": str(env.task.id), "file_type_name": "ma",
            "hash": _sha(b"x"), "export_name": "camera", "version_id": str(env.v1.id),
            "commit_id": str(commit.id), "file": SimpleUploadedFile("s.ma", b"x"),
        },
        format="multipart",
    )
    assert both.status_code == status.HTTP_400_BAD_REQUEST
    assert File.objects.filter(role="export").count() == 0


@pytest.mark.django_db
def test_export_link_moves_to_the_given_record_only(env):
    (commit,) = commits(env, 1)
    f = export(env, b"v1", version=env.v1)
    assert list(f.versions.all()) == [env.v1] and f.commits.count() == 0
    moved = export(env, b"v2", commit=commit)  # same row, now only on the commit
    assert moved.id == f.id
    assert f.versions.count() == 0 and list(f.commits.all()) == [commit]
    v2 = VersionFactory(task=env.task, version=2)
    export(env, b"v3", version=v2)
    assert f.commits.count() == 0 and list(f.versions.all()) == [v2]


# ---------------- finalize links the commit's previews ----------------


@pytest.mark.django_db
def test_finalize_with_commit_id_links_the_commits_previews_without_copies(env, settings):
    (commit,) = commits(env, 1)
    prv = preview(env, commit)
    gone = preview(env, commit, b"old", suffix="b")
    gone.soft_delete()
    pub = publish_file(env, env.v1)
    rows, disk = File.objects.exclude(role="master").count(), staged_and_produced(env, settings)
    with env.capture(execute=True):
        finalize_publish(env.v1, [pub.id], commit_id=commit.id)
    assert prv in env.v1.files.all() and gone not in env.v1.files.all()
    assert env.v1.files.get(role="preview").id == prv.id  # same File id
    assert File.objects.exclude(role="master").count() == rows  # no new rows (the master aside)
    assert prv in commit.files.all()  # still on the commit too
    # nothing new on disk except the master the finalize itself creates
    new = set(staged_and_produced(env, settings)) - set(disk)
    assert all("master" in p for p in new)


@pytest.mark.django_db
def test_finalize_without_commit_id_links_no_previews(env):
    (commit,) = commits(env, 1)
    preview(env, commit)
    pub = publish_file(env, env.v1)
    with env.capture(execute=True):
        finalize_publish(env.v1, [pub.id])
    assert env.v1.files.filter(role="preview").count() == 0


@pytest.mark.django_db
def test_retried_finalize_with_commit_id_picks_up_late_previews(env):
    (commit,) = commits(env, 1)
    pub = publish_file(env, env.v1)
    with env.capture(execute=True):
        finalize_publish(env.v1, [pub.id], commit_id=commit.id)
    late = preview(env, commit)
    with env.capture(execute=True):
        finalize_publish(env.v1, [pub.id], commit_id=commit.id)
    assert late in env.v1.files.all()


# ---------------- pruning ----------------


@pytest.mark.django_db
def test_prune_removes_wip_and_previews_of_pruned_commits_only(env):
    cs = commits(env, 4)  # commit 2 is published as v1
    wips = [wip(env, c) for c in cs]
    prvs = [preview(env, c) for c in cs]
    exps = [export(env, f"e{i}".encode(), commit=c) for i, c in enumerate(cs)]
    Commit.objects.filter(pk=cs[1].pk).update(version=env.v1)
    env.v1.files.add(prvs[1])  # as finalize(commit_id) would have
    run_prune("--keep", "1")
    active = set(File.objects.filter(deleted_at__isnull=True).values_list("id", flat=True))
    # kept: commit 4 (latest) and commit 2 (linked to a version)
    assert {wips[1].id, wips[3].id, prvs[1].id, prvs[3].id} <= active
    assert not ({wips[0].id, wips[2].id, prvs[0].id, prvs[2].id} & active)
    assert all(e.id in active for e in exps)  # exports are never pruned
    assert not (env.root / prvs[0].path).exists() and (env.root / prvs[1].path).exists()
    assert Commit.objects.filter(task=env.task).count() == 4


@pytest.mark.django_db
def test_prune_dry_run_lists_previews_and_changes_nothing(env):
    cs = commits(env, 2)
    prv = preview(env, cs[0])
    out = run_prune("--keep", "1", "--dry-run")
    assert "would delete" in out and prv.path in out
    assert File.objects.get(pk=prv.pk).deleted_at is None and (env.root / prv.path).exists()


# ---------------- deleting commits ----------------


def as_user(api_client, env, supervisor=False):
    user = UserFactory(role=SupervisorRoleFactory()) if supervisor else UserFactory()
    env.task.project.team.add(user)
    api_client.force_authenticate(user=user)
    return user


@pytest.mark.django_db
def test_commit_delete_is_hard_and_refused_while_it_holds_a_wip_file(client, env):
    (commit,) = commits(env, 1)
    f = wip(env, commit)
    response = client.delete(reverse("commit-detail", args=[commit.id]))
    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["code"] == "commit_has_files"
    assert response.json()["files"] == [str(f.id)]
    assert Commit.objects.filter(pk=commit.pk).exists()
    assert commit.files.filter(pk=f.pk).exists() and File.objects.get(pk=f.pk).deleted_at is None


@pytest.mark.django_db
def test_commit_delete_refused_for_a_preview_too(client, env):
    (commit,) = commits(env, 1)
    preview(env, commit)
    response = client.delete(reverse("commit-detail", args=[commit.id]))
    assert response.status_code == status.HTTP_409_CONFLICT


@pytest.mark.django_db
def test_commit_delete_succeeds_once_files_are_gone_and_leaves_exports(client, env):
    (commit,) = commits(env, 1)
    exp = export(env, commit=commit)
    w = wip(env, commit)
    w.soft_delete()  # as prune does
    response = client.delete(reverse("commit-detail", args=[commit.id]))
    assert response.status_code == status.HTTP_204_NO_CONTENT
    assert not Commit.objects.filter(pk=commit.pk).exists()
    assert File.objects.filter(pk=exp.pk, deleted_at__isnull=True).exists()  # export untouched


@pytest.mark.django_db
def test_preview_uploaded_to_an_already_published_commit_also_goes_on_the_version(env):
    (commit,) = commits(env, 1)
    Commit.objects.filter(pk=commit.pk).update(version=env.v1)
    prv = preview(env, commit)
    assert list(prv.versions.all()) == [env.v1] and list(prv.commits.all()) == [commit]
    # an unpublished commit's preview stays off every version
    (other,) = commits(env, 1)
    assert preview(env, other, b"other", suffix="b").versions.count() == 0


# ---------------- publish source check ----------------


def publish_from(env, source=None, content=b"pub"):
    with env.capture(execute=True):
        return upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", content), version=env.v1,
            role="publish", file_type_name="ma", declared_hash=_sha(content),
            user=env.user, source=source,
        )[0]


def finalize_via_api(client, env, pub, commit):
    with env.capture(execute=True):
        return client.post(
            reverse("task-publish", args=[env.task.id]),
            {"version_id": str(env.v1.id), "file_ids": [str(pub.id)], "commit_id": str(commit.id)},
        )


@pytest.mark.django_db
def test_finalize_with_a_publish_source_other_than_the_commits_wip_is_400(client, env):
    c1, c2 = commits(env, 2)
    wip(env, c1)
    other_wip = wip(env, c2)
    pub = publish_from(env, source=other_wip)
    response = finalize_via_api(client, env, pub, c1)
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json()["code"] == "source_mismatch"
    env.v1.refresh_from_db()
    c1.refresh_from_db()
    assert env.v1.publish_status == "pending" and c1.version_id is None  # nothing changed


@pytest.mark.django_db
def test_finalize_with_the_matching_source_is_fine(client, env):
    (commit,) = commits(env, 1)
    w = wip(env, commit)
    pub = publish_from(env, source=w)
    assert finalize_via_api(client, env, pub, commit).status_code == 200
    assert File.objects.get(pk=pub.pk).source_id == w.id


@pytest.mark.django_db
def test_finalize_sets_an_unset_publish_source_to_the_commits_wip(client, env):
    (commit,) = commits(env, 1)
    w = wip(env, commit)
    pub = publish_from(env)
    assert pub.source is None
    assert finalize_via_api(client, env, pub, commit).status_code == 200
    assert File.objects.get(pk=pub.pk).source_id == w.id


@pytest.mark.django_db
def test_finalize_leaves_source_alone_when_the_commit_has_no_wip_file(client, env):
    (commit,) = commits(env, 1)
    scene = File.objects.create(
        name="s.ma", path="s.ma", project=env.task.project, task=env.task, role="resource",
        hash="h", type=FileType.objects.get(name="ma"), upload_status="uploaded",
    )
    pub = publish_from(env, source=scene)
    assert finalize_via_api(client, env, pub, commit).status_code == 200
    assert File.objects.get(pk=pub.pk).source_id == scene.id
