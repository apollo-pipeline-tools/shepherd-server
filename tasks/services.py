import logging
import os
from time import sleep
from typing import List

from django.db import transaction, IntegrityError
from django.core.exceptions import ValidationError


from tasks.models import CommitCounter, Task, Version, Commit, VersionCounter
from core.fields import clean_name_part
from files.models import File, FileType
from naming import resolve_path
from users.models import User

logger = logging.getLogger(__name__)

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


# Linked to a version without being part of what its publish finalized
ATTACHED_ROLES = ("master", "export", "preview")


def _active_publish_files(version):
    return version.files.filter(role="publish", deleted_at__isnull=True)


def finalize_publish(version, file_ids):
    """
    Links already-uploaded files to a reserved version, marks it complete and
    points the task's master at it. A version needs exactly one active publish
    file. Naturally idempotent -- a retried finalize with the same file set
    returns the current state instead of erroring.
    """
    requested_ids = {str(fid) for fid in file_ids}
    files = File.objects.filter(id__in=file_ids)

    if files.count() != len(requested_ids):
        raise ValidationError("One or more file_ids do not exist.")

    if version.publish_status == "complete":
        # the master, exports and previews can be linked to the version at any time;
        # they are not part of what was published, so they don't affect a retry
        current_ids = {
            str(f.id) for f in version.files.exclude(role__in=ATTACHED_ROLES)
        }
        requested_core = {
            str(f.id) for f in files.exclude(role__in=ATTACHED_ROLES)
        }
        if current_ids == requested_core:
            return version
        raise ValidationError(
            "Version is already complete with a different set of files."
        )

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

    publish_count = files.filter(role="publish", deleted_at__isnull=True).count()
    if publish_count != 1:
        raise ValidationError(
            f"A version needs exactly one publish file; got {publish_count}."
        )
    with transaction.atomic():
        # add, not set: previews/exports already linked to the version stay as they are
        version.files.add(*files)
        if _active_publish_files(version).count() != 1:
            raise ValidationError(
                "A version needs exactly one publish file; it would have "
                f"{_active_publish_files(version).count()}."
            )
        version.publish_status = "complete"
        version.save(update_fields=["publish_status"])
        point_master(version)

    return version


class PublishNotReadyError(Exception):
    """A manual master change was refused: the version can't be the master yet."""


def point_master(version, *, manual=False):
    """
    Make the task's single master a copy of this version's publish file.

    Runs under a lock on the Task row, so concurrent finalizes serialise.
    Automatic calls never move the master back to an older version; manual
    ones (rollback) always do. The master row is updated in place, never
    duplicated, and is linked only to the version it currently mirrors.
    """
    from files.services import dispatch_copy

    with transaction.atomic():
        task = Task.objects.select_for_update().get(pk=version.task_id)
        publish = _active_publish_files(version).first()
        if manual:
            # judged under the lock, on fresh rows, not on what the caller saw earlier
            status = Version.objects.values_list("publish_status", flat=True).get(pk=version.pk)
            if status != "complete":
                raise PublishNotReadyError("Only a completed version can become the master.")
            if publish is None or publish.save_status != "copy_successful":
                raise PublishNotReadyError(
                    "The version's publish file has not been copied successfully."
                )
        if publish is None:
            raise ValidationError("This version has no publish file to make master.")

        master = (
            File.objects.filter(task=task, role="master", deleted_at__isnull=True)
            .select_related("source")
            .first()
        )

        if master and not manual and master.source_id:
            current = (
                Version.objects.filter(task=task, files=master.source)
                .order_by("-version")
                .first()
            )
            if current and current.version > version.version:
                return master  # master already mirrors a newer version

        ext = os.path.splitext(publish.name)[1].lstrip(".").lower()
        task_loaded = Task.objects.select_related(*TASK_RELATED).get(pk=task.pk)
        path = _resolve(task_loaded, role="master", ext=ext)

        if master is None:
            master = File(task=task, role="master")
        elif master.path != path["path"]:
            logger.warning(
                "Master path for task %s changed from %s to %s; the old file is left on disk",
                task.pk,
                master.path,
                path["path"],
            )
        unchanged = (
            master.pk is not None
            and master.path == path["path"]
            and master.hash == publish.hash
            and master.save_status == "copy_successful"
        )

        master.source = publish
        if not unchanged:
            master.name = path["name"]
            master.path = path["path"]
            master.project = publish.project
            master.type = publish.type
            master.hash = publish.hash
            master.size = publish.size
            master.storage_mode = publish.storage_mode
            master.uploaded_by = publish.uploaded_by
            master.upload_status = "uploaded"
            master.save_status = "pending"
        master.save()

        # the master is in exactly one version's files: the one it mirrors
        stale = master.versions.exclude(pk=version.pk)
        if stale.exists():
            master.versions.remove(*stale)
        version.files.add(master)

        if not unchanged:
            dispatch_copy(master)
        return master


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


TASK_RELATED = (
    "cut_unit__parent__parent",
    "cut_unit__project",
    "asset_variation__head__project",
    "asset_variation__head__type",
    "type",
)


def _resolve(task, *, role, ext, version_number=None, export_name="", suffix=""):
    """Run naming for an already-loaded task; shared by generate_path and point_master."""
    resolved = resolve_path(
        task,
        role=role,
        ext=ext,
        version_number=version_number,
        export_name=export_name,
        suffix=suffix,
    )
    return {
        "name": resolved.filename,
        "directory": resolved.directory,
        "path": resolved.path,
    }


def generate_path(version, role, ext, export_name="", suffix="", *, task=None):
    """
    Thin wrapper over naming.resolve_path. All paths are relative to the project root_dir.

    Exports are version-free: the version is optional and never reaches the path.
    Every other role needs the version. `task` is only needed when there is no
    version; given both, they must agree.
    """
    if role == "wip":
        raise ValidationError("WIP paths come from commits; not supported yet")
    if role == "master":
        raise ValidationError("The master role is server-only and cannot be uploaded")
    if version is None and task is None:
        raise ValidationError("A version (or, for exports, a task) is required.")
    if version is None and role != "export":
        raise ValidationError(f"A version is required for the '{role}' role.")
    if version is not None and task is not None and version.task_id != task.pk:
        raise ValidationError("The version does not belong to the task.")
    task_id = task.pk if task is not None else version.task_id

    ext = (ext or "").strip().lstrip(".").lower()
    if not ext or not FileType.objects.filter(
        deleted_at__isnull=True, extensions__contains=[ext]
    ).exists():
        raise ValidationError(f"unsupported extension '{ext}'")

    export_name = clean_name_part(export_name, "export_name")
    suffix = clean_name_part(suffix, "suffix")

    task = Task.objects.select_related(*TASK_RELATED).get(pk=task_id)
    return _resolve(
        task,
        role=role,
        ext=ext,
        version_number=None if role == "export" else version.version,
        export_name=export_name,
        suffix=suffix,
    )
