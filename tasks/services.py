from time import sleep
from typing import List

from django.db import transaction, IntegrityError
from django.core.exceptions import ValidationError


from tasks.models import CommitCounter, Task, Version, Commit, VersionCounter
from files.models import File
from users.models import User

# def reserve_version(task, person, max_retries=3):
#     """
#     Atomically assigns the next version number for a task. select_for_update
#     locks existing Version rows during read-increment-write; the unique
#     constraint above is the real guarantee, this just avoids hitting it in
#     the common case. On IntegrityError, retry with a fresh number.
#     """
#     for _ in range(max_retries):
#         try:
#             with transaction.atomic():
#                 last = (
#                     Version.objects.select_for_update()
#                     .filter(task=task)
#                     .order_by("-version")
#                     .first()
#                 )
#                 next_number = (last.version + 1) if last else 1
#                 return Version.objects.create(
#                     task=task, version=next_number, person=person
#                 )
#         except IntegrityError:
#             continue
#         sleep(1)
#     raise RuntimeError("Could not reserve a version number after several attempts.")


def reserve_version(task, person):
    """
    I didn't use advisory lock in here because first of all the service currently runs at a scale where atomic and advisory lock have indistinguishable differences.
    Also the current code is much more readable for other developers.
    """
    with transaction.atomic():
        counter, _ = VersionCounter.objects.select_for_update().get_or_create(task=task)
        counter.current += 1
        counter.save(update_fields=["current"])

        return Version.objects.create(task=task, version=counter.current, person=person)


def create_commit(task, person, message="", metadata=None, max_retries=3):
    """Same pattern as reserve_version -- Commit.number has no auto-assignment today."""
    for _ in range(max_retries):
        try:
            with transaction.atomic():
                last = (
                    Commit.objects.select_for_update()
                    .filter(task=task)
                    .order_by("-number")
                    .first()
                )
                next_number = (last.number + 1) if last else 1
                return Commit.objects.create(
                    task=task,
                    number=next_number,
                    person=person,
                    message=message,
                    metadata=metadata or {},
                )
        except IntegrityError:
            continue
    raise RuntimeError("Could not assign a commit number after several attempts.")


def reserve_commit(task, person, message="", metadata=""):
    with transaction.atomic():
        counter, _ = CommitCounter.objects.select_for_update().get_or_create(task=task)
        counter.current += 1
        counter.save(update_fields=["current"])
        return Commit.objects.create(
            task=task,
            number=counter.current,
            message=message,
            person=person,
            metadata=metadata or {},
        )


def finalize_publish(version, file_ids):
    """
    Links already-uploaded files to a reserved version, marks it complete.
    Naturally idempotent -- a retried finalize with the same file set
    returns the current state instead of erroring.
    """
    requested_ids = {str(fid) for fid in file_ids}

    if version.publish_status == "complete":
        current_ids = {str(f.id) for f in version.files.all()}
        if current_ids == requested_ids:
            return version
        raise ValidationError(
            "Version is already complete with a different set of files."
        )

    files = File.objects.filter(id__in=file_ids)

    if files.count() != len(file_ids):
        raise ValidationError("One or more file_ids do not exist.")

    # Files carry the project of the version they were uploaded against;
    # anything else (another project, or a legacy row with no project) is refused.
    foreign = files.exclude(project=version.task.project)
    if foreign.exists():
        raise ValidationError(
            f"Files belong to a different project: {[str(f.id) for f in foreign]}"
        )

    not_ready = files.exclude(upload_status="uploaded", save_status="copy_successful")
    if not_ready.exists():
        raise ValidationError(
            f"All files must be fully uploaded before finalizing. Not ready: {[str(f.id) for f in not_ready]}"
        )
    with transaction.atomic():
        version.files.set(files)
        version.publish_status = "complete"
        version.save(update_fields=["publish_status"])

    return version


def assign_task(task: Task, users: List[User] = None, user_ids: List[str] = None):
    if user_ids:
        task.assignee.add(*User.objects.filter(id__in=user_ids))
    else:
        task.assignee.add(*users)


def unassign_task(task: Task, users: List[User] = None, user_ids: List[str] = None):
    if user_ids:
        task.assignee.remove(*User.objects.filter(id__in=user_ids))
    else:
        task.assignee.remove(*users)


def subscribe_single_user(task: Task, user: User) -> bool:
    if task.watcher.filter(id=user.id).exists():
        task.watcher.remove(user)
        watching = False
    else:
        task.watcher.add(user)
        watching = True
    return watching


def subscribe_multiple_users(task, user_ids: List[str]) -> None:
    task.watcher.add(*User.objects.filter(id__in=user_ids))


def unsubscribe_multiple_users(task: Task, user_ids: List[str]) -> None:
    task.watcher.remove(*User.objects.filter(id__in=user_ids))


def generate_path(version: Version, role, file_type, export_name=None):

    if role == "export" and not export_name:
        raise ValidationError("export_name is required when role is 'export'.")

    from utils.naming import generate_filename, generate_folder_path

    context = {
        "task": version.task,
        "version": version.version,
        "role": role,
        "file_type": file_type,
        "export_name": export_name,
    }
    return {"name": generate_filename(context), "path": generate_folder_path(context)}
