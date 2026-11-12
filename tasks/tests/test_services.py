import uuid
import os
import pytest
import threading
import time
from django.core.exceptions import ValidationError
from django.db import connection
from django.db.utils import IntegrityError
from naming import NamingError
from tasks.tests.scenarios import shot_version
from tasks.services import (
    reserve_commit,
    finalize_publish,
    assign_task,
    reserve_version,
    generate_path,
)
from tasks.tests.factories import (
    TaskFactory,
    VersionFactory,
    VersionCounterFactory,
    CommitCounterFactory,
    CommitFactory,
)
from users.tests.factories import UserFactory
from productions.tests.factories import CutUnitFactory
from files.tests.factories import FileFactory
from tasks.models import Version, Task, VersionCounter, Commit, CommitCounter


@pytest.mark.django_db
def test_reserve_version_first_version_is_number_one():
    task = TaskFactory(cut_unit=CutUnitFactory())
    person = UserFactory()
    version = reserve_version(task, person)
    assert version.version == 1


@pytest.mark.django_db
def test_reserve_version_increments_from_last():
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task)
    person = UserFactory()

    VersionCounterFactory(task=task)
    assert reserve_version(task, person).version == 2


@pytest.mark.django_db(transaction=True)
def test_reserve_version_concurrent_calls_never_collide():
    """
    Real concurrency, not simulated: N threads, each its own DB connection
    (transaction=True is required for this to be meaningful -- the default
    django_db fixture wraps the whole test in one transaction, which would
    hide any real race entirely). A Barrier forces every thread to call
    reserve_version at as close to the same instant as possible, since
    just calling .start() in a loop tends to let threads finish before the
    next one even starts on a fast local DB.
    """
    task = TaskFactory(cut_unit=CutUnitFactory())

    n = 50
    barrier = threading.Barrier(n)
    results = []
    errors = []
    lock = threading.Lock()

    def worker():
        barrier.wait()
        try:
            person = UserFactory()
            v = reserve_version(task, person)
            with lock:
                results.append(v.version)
        except Exception as e:
            with lock:
                errors.append(e)
        finally:
            connection.close()

    start = time.time()
    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print(time.time() - start)
    print("results", len(results))
    print("errors", len(errors))
    assert not errors
    assert sorted(results) == list(range(1, n + 1))
    assert Version.objects.filter(task=task).count() == n
    assert VersionCounter.objects.get(task=task).current == n


@pytest.mark.django_db
def test_reserve_version_counters_are_independent_per_task():
    task_a = TaskFactory(cut_unit=CutUnitFactory())
    task_b = TaskFactory(cut_unit=CutUnitFactory())
    person = UserFactory()

    version_a = reserve_version(task_a, person)
    version_b = reserve_version(task_b, person)

    assert version_a.version == 1
    assert version_b.version == 1


@pytest.mark.django_db
def test_reserve_commit_first_commit_is_number_one():
    task = TaskFactory(cut_unit=CutUnitFactory())
    person = UserFactory()
    commit = reserve_commit(task, person, message="rough blocking")
    assert commit.number == 1


@pytest.mark.django_db
def test_reserve_commit_increments_from_last():
    task = TaskFactory(cut_unit=CutUnitFactory())
    person = UserFactory()
    reserve_commit(task, person)
    second = reserve_commit(task, person)
    assert second.number == 2


@pytest.mark.django_db(transaction=True)
def test_reserve_commit_concurrent_calls_never_collide():
    task = TaskFactory(cut_unit=CutUnitFactory())
    person = UserFactory()
    n = 10
    barrier = threading.Barrier(n)
    results = []
    errors = []
    lock = threading.Lock()

    def worker():
        barrier.wait()
        try:
            c = reserve_commit(task, person)
            with lock:
                results.append(c.number)
        except Exception as e:
            with lock:
                errors.append(e)
        finally:
            connection.close()

    threads = [threading.Thread(target=worker) for _ in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert sorted(results) == list(range(1, n + 1))
    assert Commit.objects.filter(task=task).count() == n
    assert CommitCounter.objects.get(task=task).current == n


@pytest.mark.django_db
def test_finalize_publish_links_files_and_marks_complete():
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task, publish_status="pending")
    f1 = FileFactory(
        upload_status="uploaded",
        save_status="copy_successful",
        project=task.cut_unit.project,
        task=task,
    )
    f2 = FileFactory(
        role="preview",
        upload_status="uploaded",
        save_status="copy_successful",
        project=task.cut_unit.project,
        task=task,
    )

    result = finalize_publish(version, [f1.id, f2.id])

    assert result.publish_status == "complete"
    # the task's master is linked to the version too; it isn't part of what was published
    assert set(result.files.exclude(role="master")) == {f1, f2}
    # for file in result.files.all():
    #     os.remove(file.path)


@pytest.mark.django_db
def test_finalize_publish_rejects_files_not_uploaded():
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task, publish_status="pending")
    f1 = FileFactory(
        upload_status="uploading",
        save_status="pending",
        project=task.cut_unit.project,
        task=task,
    )

    with pytest.raises(ValidationError):
        finalize_publish(version, [f1.id])


@pytest.mark.django_db
def test_finalize_publish_rejects_files_not_copied_to_production():
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task, publish_status="pending")
    # uploaded, but the staging->production copy hasn't finished -- this is
    # the exact bug the save_status check was added to catch
    f1 = FileFactory(
        upload_status="uploaded",
        save_status="pending",
        project=task.cut_unit.project,
        task=task,
    )

    with pytest.raises(ValidationError):
        finalize_publish(version, [f1.id])


@pytest.mark.django_db
def test_finalize_publish_rejects_nonexistent_file_ids():
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task, publish_status="pending")
    with pytest.raises(ValidationError):
        finalize_publish(version, [uuid.uuid4()])


@pytest.mark.django_db
def test_finalize_publish_repeated_call_same_files_is_noop():
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task, publish_status="pending")
    f1 = FileFactory(
        upload_status="uploaded",
        save_status="copy_successful",
        project=task.cut_unit.project,
        task=task,
    )

    first = finalize_publish(version, [f1.id])
    second = finalize_publish(version, [f1.id])

    assert first.publish_status == "complete"
    assert second.publish_status == "complete"
    assert set(second.files.exclude(role="master")) == {f1}


@pytest.mark.django_db
def test_finalize_publish_repeated_call_different_files_raises():
    task = TaskFactory(cut_unit=CutUnitFactory())
    version = VersionFactory(task=task, publish_status="pending")
    f1 = FileFactory(
        upload_status="uploaded",
        save_status="copy_successful",
        project=task.cut_unit.project,
        task=task,
    )
    f2 = FileFactory(
        upload_status="uploaded",
        save_status="copy_successful",
        project=task.cut_unit.project,
        task=task,
    )

    finalize_publish(version, [f1.id])

    with pytest.raises(ValidationError):
        finalize_publish(version, [f2.id])


@pytest.mark.django_db
def test_generate_path_returns_name_directory_path():
    version = shot_version(version=3)
    result = generate_path(version, role="publish", ext=".MA", suffix="Diffuse")
    assert set(result) == {"name", "directory", "path"}
    assert result["path"] == f"{result['directory']}/{result['name']}"
    assert "_v003_" in result["name"] and result["name"].endswith("_diffuse.ma")


@pytest.mark.django_db
@pytest.mark.parametrize("role", ["wip", "master"])
def test_generate_path_refuses_master_and_wip_without_a_commit(role):
    with pytest.raises(ValidationError):
        generate_path(shot_version(), role=role, ext="ma")


@pytest.mark.django_db
def test_generate_path_unsupported_extension():
    with pytest.raises(ValidationError, match="unsupported extension 'exe'"):
        generate_path(shot_version(), role="publish", ext="exe")


@pytest.mark.django_db
def test_generate_path_validates_suffix_and_export_name():
    version = shot_version()
    with pytest.raises(ValidationError):
        generate_path(version, role="publish", ext="ma", suffix="a b")
    with pytest.raises(ValidationError):
        generate_path(version, role="export", ext="ma", export_name="con")


@pytest.mark.django_db
def test_generate_path_export_without_export_name_is_a_naming_error():
    with pytest.raises(NamingError):
        generate_path(shot_version(), role="export", ext="ma")
