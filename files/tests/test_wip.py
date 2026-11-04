"""Phase 3d: WIP (commit) files on the server, finalize linking commits, pruning."""

import hashlib
from io import StringIO
from types import SimpleNamespace

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError
from django.urls import reverse
from rest_framework import status

from files.models import File
from files.services import upload_file
from tasks.models import Commit
from tasks.services import finalize_publish, reserve_commit
from tasks.tests.factories import VersionFactory
from tasks.tests.scenarios import shot_version
from users.tests.factories import ClientRoleFactory, UserFactory

WIP_DIR = "film/sh010/anm/wip"


def _sha(content):
    return hashlib.sha256(content).hexdigest()


@pytest.fixture
def env(settings, tmp_path, django_capture_on_commit_callbacks):
    settings.FILE_STAGING_ROOT = str(tmp_path / "staging")
    settings.FILE_COPY_MODE = "inline"
    settings.WIP_KEEP_LAST = None
    v1 = shot_version(root_dir=str(tmp_path / "prj"))
    user = UserFactory()
    v1.task.project.team.add(user)
    return SimpleNamespace(
        task=v1.task, v1=v1, user=user, root=tmp_path / "prj", capture=django_capture_on_commit_callbacks
    )


@pytest.fixture
def client(api_client, env):
    api_client.force_authenticate(user=env.user)
    return api_client


def wip(env, commit, content=None, suffix=None):
    content = content or f"wip bytes {commit.number}".encode()
    with env.capture(execute=True):
        return upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", content),
            commit=commit, role="wip", file_type_name="ma",
            declared_hash=_sha(content), user=env.user, suffix=suffix,
        )[0]


def commits(env, n, task=None):
    return [reserve_commit(task or env.task, env.user, message=f"c{i}") for i in range(1, n + 1)]


def api_wip(client, env, content, **fields):
    data = {
        "role": "wip", "file_type_name": "ma", "hash": _sha(content),
        "file": SimpleUploadedFile("scene.ma", content), **fields,
    }
    with env.capture(execute=True):
        return client.post(reverse("file-upload"), data, format="multipart")


# ---------------- upload ----------------


@pytest.mark.django_db
def test_wip_upload_lands_in_the_wip_folder_named_after_the_commit(env):
    (commit,) = commits(env, 1)
    f = wip(env, commit)
    assert f.path == f"{WIP_DIR}/prj_sh010_anm_wip_v001.ma"
    assert f.role == "wip" and list(f.commits.all()) == [commit] and f.task == env.task
    assert f.save_status == "copy_successful"
    assert (env.root / f.path).read_bytes() == b"wip bytes 1"
    assert f.versions.count() == 0
    assert not File.objects.filter(role="master").exists()  # wip never touches the master


@pytest.mark.django_db
def test_wip_path_uses_the_commit_number_and_suffix(env):
    c1, c2 = commits(env, 2)
    assert wip(env, c2, suffix="Rough").path == f"{WIP_DIR}/prj_sh010_anm_wip_v002_rough.ma"


@pytest.mark.django_db
def test_store_wip_off_is_400_wip_storage_disabled(client, env):
    (commit,) = commits(env, 1)
    env.task.project.store_wip = False
    env.task.project.save()
    response = api_wip(client, env, b"x", commit_id=str(commit.id))
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    assert response.json()["code"] == "wip_storage_disabled"
    assert not File.objects.filter(role="wip").exists()


@pytest.mark.django_db
def test_second_wip_file_on_a_commit_is_409_and_identical_one_is_deduped(client, env):
    (commit,) = commits(env, 1)
    first = api_wip(client, env, b"one", commit_id=str(commit.id), suffix="a")
    assert first.status_code == status.HTTP_201_CREATED, first.json()
    other_name = api_wip(client, env, b"two", commit_id=str(commit.id), suffix="b")
    assert other_name.status_code == status.HTTP_409_CONFLICT
    assert other_name.json()["code"] == "wip_exists"
    same_path = api_wip(client, env, b"two", commit_id=str(commit.id), suffix="a")
    assert same_path.status_code == status.HTTP_409_CONFLICT
    assert same_path.json()["code"] == "path_conflict"
    dedup = api_wip(client, env, b"one", commit_id=str(commit.id), suffix="a")
    assert dedup.status_code == status.HTTP_200_OK
    assert dedup.json()["id"] == first.json()["id"]
    assert File.objects.filter(role="wip").count() == 1


@pytest.mark.django_db
def test_wip_needs_a_commit_of_the_given_task(client, env):
    no_commit = api_wip(client, env, b"x")
    assert no_commit.status_code == status.HTTP_400_BAD_REQUEST
    other_task = shot_version(project_code="other").task
    other_task.project.team.add(env.user)
    (foreign,) = commits(env, 1, task=other_task)
    mismatch = api_wip(client, env, b"x", commit_id=str(foreign.id), task_id=str(env.task.id))
    assert mismatch.status_code == status.HTTP_404_NOT_FOUND


@pytest.mark.django_db
def test_generate_path_for_wip_takes_a_commit_id(client, env):
    (commit,) = commits(env, 1)
    url = reverse("task-generate-path-action", args=[env.task.id])
    ok = client.post(url, {"role": "wip", "file_type": "ma", "commit_id": str(commit.id)})
    assert ok.status_code == 200, ok.json()
    assert ok.json()["path"] == f"{WIP_DIR}/prj_sh010_anm_wip_v001.ma"
    assert client.post(url, {"role": "wip", "file_type": "ma"}).status_code == 400


# ---------------- finalize with a commit ----------------


def _publish_file(env, version):
    with env.capture(execute=True):
        return upload_file(
            uploaded_file=SimpleUploadedFile("scene.ma", b"published"),
            version=version, role="publish", file_type_name="ma",
            declared_hash=_sha(b"published"), user=env.user,
        )[0]


@pytest.mark.django_db
def test_finalize_with_commit_id_links_the_commit(client, env):
    (commit,) = commits(env, 1)
    pub = _publish_file(env, env.v1)
    with env.capture(execute=True):
        response = client.post(
            reverse("task-publish", args=[env.task.id]),
            {"version_id": str(env.v1.id), "file_ids": [str(pub.id)], "commit_id": str(commit.id)},
        )
    assert response.status_code == 200, response.json()
    commit.refresh_from_db()
    assert commit.version_id == env.v1.id and commit.is_pushed


@pytest.mark.django_db
def test_finalize_with_another_tasks_commit_is_400_and_changes_nothing(client, env):
    other_task = shot_version(project_code="other").task
    (foreign,) = commits(env, 1, task=other_task)
    pub = _publish_file(env, env.v1)
    response = client.post(
        reverse("task-publish", args=[env.task.id]),
        {"version_id": str(env.v1.id), "file_ids": [str(pub.id)], "commit_id": str(foreign.id)},
    )
    assert response.status_code == status.HTTP_400_BAD_REQUEST
    env.v1.refresh_from_db()
    assert env.v1.publish_status != "complete"
    foreign.refresh_from_db()
    assert foreign.version_id is None


@pytest.mark.django_db
def test_finalize_refuses_a_commit_already_linked_to_another_version(env):
    (commit,) = commits(env, 1)
    v2 = VersionFactory(task=env.task, version=2)
    Commit.objects.filter(pk=commit.pk).update(version=v2)
    pub = _publish_file(env, env.v1)
    with pytest.raises(Exception, match="already linked"):
        finalize_publish(env.v1, [pub.id], commit_id=commit.id)
    env.v1.refresh_from_db()
    assert env.v1.publish_status != "complete"


@pytest.mark.django_db
def test_finalize_commit_link_is_idempotent_on_retry(env):
    (commit,) = commits(env, 1)
    pub = _publish_file(env, env.v1)
    with env.capture(execute=True):
        finalize_publish(env.v1, [pub.id], commit_id=commit.id)
        finalize_publish(env.v1, [pub.id], commit_id=commit.id)
    commit.refresh_from_db()
    assert commit.version_id == env.v1.id


# ---------------- pruning ----------------


def run_prune(*args):
    out = StringIO()
    call_command("prune_wip", *args, stdout=out, stderr=StringIO())
    return out.getvalue()


def five_commits(env):
    """5 commits with a wip file each; commit 2 was published as v1."""
    cs = commits(env, 5)
    files = [wip(env, c) for c in cs]
    Commit.objects.filter(pk=cs[1].pk).update(version=env.v1)
    return cs, files


def on_disk(env, f):
    return (env.root / f.path).exists()


@pytest.mark.django_db
def test_prune_without_a_setting_or_flag_does_nothing(env):
    cs, files = five_commits(env)
    assert "disabled" in run_prune()
    assert all(on_disk(env, f) for f in files)
    assert File.objects.filter(role="wip", deleted_at__isnull=True).count() == 5


@pytest.mark.django_db
def test_prune_keep_2_keeps_latest_and_version_linked_commits(env):
    cs, files = five_commits(env)
    out = run_prune("--keep", "2")
    assert [on_disk(env, f) for f in files] == [False, True, False, True, True]
    active = set(File.objects.filter(role="wip", deleted_at__isnull=True).values_list("commits__number", flat=True))
    assert active == {2, 4, 5}
    assert File.objects.filter(role="wip").count() == 5  # soft-deleted, not removed
    assert Commit.objects.filter(task=env.task).count() == 5  # commits stay
    assert "Deleted 2 wip/preview file(s)" in out
    assert f"{files[0].size + files[2].size} bytes" in out


@pytest.mark.django_db
def test_prune_dry_run_deletes_nothing_but_lists_what_would_go(env):
    cs, files = five_commits(env)
    out = run_prune("--keep", "2", "--dry-run")
    assert all(on_disk(env, f) for f in files)
    assert File.objects.filter(role="wip", deleted_at__isnull=True).count() == 5
    assert "Would delete 2 wip/preview file(s)" in out
    assert files[0].path in out and files[2].path in out and files[3].path not in out


@pytest.mark.django_db
def test_prune_uses_the_setting_when_no_flag_is_given(env, settings):
    cs, files = five_commits(env)
    settings.WIP_KEEP_LAST = 2
    run_prune()
    assert [on_disk(env, f) for f in files] == [False, True, False, True, True]
    # --keep overrides the setting
    run_prune("--keep", "1")
    assert [on_disk(env, f) for f in files] == [False, True, False, False, True]


@pytest.mark.django_db
def test_prune_tolerates_a_file_already_missing_from_disk(env):
    cs, files = five_commits(env)
    (env.root / files[0].path).unlink()
    out = run_prune("--keep", "2")
    assert "Deleted 2 wip/preview file(s)" in out
    assert File.objects.get(pk=files[0].pk).deleted_at is not None


@pytest.mark.django_db
def test_prune_project_filter_leaves_other_projects_alone(env, tmp_path):
    cs, files = five_commits(env)
    other = shot_version(root_dir=str(tmp_path / "other"), project_code="other")
    other_files = [wip(env, c) for c in commits(env, 3, task=other.task)]
    run_prune("--keep", "1", "--project", "other")
    assert all(on_disk(env, f) for f in files)
    assert [(tmp_path / "other" / f.path).exists() for f in other_files] == [False, False, True]
    with pytest.raises(CommandError):
        run_prune("--keep", "1", "--project", "nope")


@pytest.mark.django_db
def test_prune_keep_0_keeps_only_version_linked_commits(env):
    cs, files = five_commits(env)
    run_prune("--keep", "0")
    assert [on_disk(env, f) for f in files] == [False, True, False, False, False]


# ---------------- visibility ----------------


@pytest.mark.django_db
def test_clients_cannot_list_or_fetch_wip_files(api_client, env):
    (commit,) = commits(env, 1)
    f = wip(env, commit)
    env.task.status.is_client_allowed = True  # the task is visible; only the role hides it
    env.task.status.save()
    client_user = UserFactory(role=ClientRoleFactory())
    env.task.project.clients.add(client_user)
    api_client.force_authenticate(user=client_user)
    ids = {r["id"] for r in api_client.get(reverse("file-list")).json()["results"]}
    assert str(f.id) not in ids
    assert api_client.get(reverse("file-detail", args=[f.id])).status_code == 404
