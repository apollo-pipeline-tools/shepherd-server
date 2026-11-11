import os
import uuid

import pytest
from django.core.management import CommandError, call_command

from files.models import File, FileType
from files.storage import get_staging_path
from productions.models import CutUnit, Project
from productions.tests.factories import CutUnitFactory, ProjectFactory
from tasks.models import PriorityLevel, Task, TaskStatus, TaskType, Version
from tasks.tests.factories import (
    PriorityLevelFactory,
    TaskFactory,
    TaskStatusFactory,
    TaskTypeFactory,
    VersionFactory,
)
from users.models import JWTToken
from users.tests.factories import UserFactory

SFX = "abc123"
OTHER = "def456"


def smoke_run(sfx, project, root):
    """What one smoke run leaves: a task with a version and a file on disk, plus its types."""
    task_type = TaskTypeFactory(short_name=f"st{sfx}")
    status = TaskStatusFactory(short_name=f"st_wip{sfx}")
    prio = PriorityLevelFactory(name=f"Smoke {sfx}")
    ftype = FileType.objects.create(name=f"smk_scene_{sfx}", extensions=["ma"], package=False)
    shot = CutUnitFactory(project=project, name=f"sh{sfx}", type="shot")
    task = TaskFactory(cut_unit=shot, type=task_type, status=status, priority=prio)
    VersionFactory(task=task, version=1)
    rel = f"film/sh{sfx}/{sfx}.ma"
    disk = root / project.root_dir / rel
    disk.parent.mkdir(parents=True)
    disk.write_bytes(b"x" * 10)
    f = File.objects.create(
        name=f"{sfx}.ma", path=rel, size=10, hash=sfx, type=ftype, task=task,
        project=project, role="publish", upload_status="uploaded", save_status="copy_successful",
    )
    return task, f, disk


@pytest.fixture
def storage(settings, tmp_path):
    settings.DEBUG = True
    settings.SERVER_STORAGE_ROOT = str(tmp_path / "projects")
    settings.FILE_STAGING_ROOT = str(tmp_path / "staging")
    (tmp_path / "projects").mkdir()
    (tmp_path / "staging").mkdir()
    return tmp_path / "projects"


@pytest.mark.django_db
def test_cleanup_removes_one_run_and_leaves_the_rest(storage, settings):
    seed = ProjectFactory(code="smoke-seed", root_dir="smoke-seed")
    task, f, disk = smoke_run(SFX, seed, storage)
    other_task, other_file, other_disk = smoke_run(OTHER, seed, storage)
    key = uuid.uuid4()
    blob = storage.parent / "staging" / str(key)[:2] / str(key)
    blob.parent.mkdir(parents=True)
    blob.write_bytes(b"y")
    user = UserFactory(username=f"smk_remote_{SFX}")
    JWTToken.objects.create(user=UserFactory(), refresh_token="t1", expires_time="2030-01-01T00:00:00Z",
                            browser=f"shepherd-smoke/{SFX}")

    call_command("smoke_cleanup", suffix=SFX, staging_key=[str(key)])

    assert not disk.exists() and not blob.exists()
    assert not (storage / "smoke-seed" / "film" / f"sh{SFX}").exists()  # the empty folder went too
    assert not Task.objects.filter(pk=task.pk).exists()
    assert not File.objects.filter(pk=f.pk).exists()
    assert not Version.objects.filter(task_id=task.pk).exists()
    assert not CutUnit.objects.filter(name=f"sh{SFX}").exists()
    assert not TaskType.objects.filter(short_name=f"st{SFX}").exists()
    assert not TaskStatus.objects.filter(short_name=f"st_wip{SFX}").exists()
    assert not PriorityLevel.objects.filter(name=f"Smoke {SFX}").exists()
    assert not FileType.objects.filter(name=f"smk_scene_{SFX}").exists()
    assert not JWTToken.objects.filter(browser=f"shepherd-smoke/{SFX}").exists()
    assert not type(user).objects.filter(pk=user.pk).exists()
    # the other run, and the seed project, are untouched
    assert other_disk.exists() and Task.objects.filter(pk=other_task.pk).exists()
    assert File.objects.filter(pk=other_file.pk).exists()
    assert Project.objects.filter(code="smoke-seed").exists()


@pytest.mark.django_db
def test_cleanup_removes_bundle_members_but_nothing_else_in_the_folder(storage):
    seed = ProjectFactory(code="smoke-seed", root_dir="smoke-seed")
    task, f, disk = smoke_run(SFX, seed, storage)
    folder = storage / "smoke-seed" / "film" / f"sh{SFX}" / "pub" / "export" / "bun"
    folder.mkdir(parents=True)
    (folder / "a.png").write_bytes(b"1")
    (folder / "keep.txt").write_bytes(b"2")
    File.objects.create(
        name="bun", path=f"film/sh{SFX}/pub/export/bun", size=1, hash="h", type=FileType.objects.get(name=f"smk_scene_{SFX}"),
        task=task, project=seed, role="export", kind="bundle", manifest=[{"name": "a.png", "size": 1, "hash": "h"}],
        upload_status="uploaded", save_status="copy_successful",
    )

    call_command("smoke_cleanup", suffix=SFX)

    assert not (folder / "a.png").exists()
    assert (folder / "keep.txt").exists()  # not in the manifest


@pytest.mark.django_db
def test_dry_run_changes_nothing(storage):
    seed = ProjectFactory(code="smoke-seed", root_dir="smoke-seed")
    task, f, disk = smoke_run(SFX, seed, storage)
    call_command("smoke_cleanup", suffix=SFX, dry_run=True)
    assert disk.exists() and Task.objects.filter(pk=task.pk).exists() and File.objects.filter(pk=f.pk).exists()


@pytest.mark.django_db
def test_all_finds_every_suffix_and_empties_the_seed_folder(storage):
    seed = ProjectFactory(code="smoke-seed", root_dir="smoke-seed")
    task_a, _, disk_a = smoke_run(SFX, seed, storage)
    task_b, _, disk_b = smoke_run(OTHER, seed, storage)
    stray = storage / "smoke-seed" / "film" / "left-from-a-flushed-db.ma"
    stray.write_bytes(b"z")
    keep = TaskTypeFactory(short_name="anm")  # not a smoke name

    call_command("smoke_cleanup", all=True)

    assert not Task.objects.filter(pk__in=[task_a.pk, task_b.pk]).exists()
    assert not disk_a.exists() and not disk_b.exists() and not stray.exists()
    assert (storage / "smoke-seed").is_dir()  # the folder itself stays
    assert TaskType.objects.filter(pk=keep.pk).exists()


@pytest.mark.django_db
def test_refuses_without_debug_or_with_bad_arguments(settings, storage):
    with pytest.raises(CommandError):
        call_command("smoke_cleanup")  # neither --suffix nor --all
    with pytest.raises(CommandError):
        call_command("smoke_cleanup", suffix="not-hex")
    settings.DEBUG = False
    with pytest.raises(CommandError):
        call_command("smoke_cleanup", suffix=SFX)
