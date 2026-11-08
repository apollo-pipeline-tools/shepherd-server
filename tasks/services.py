import logging
import os
import uuid
from time import sleep
from typing import List

from django.conf import settings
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


# Roles stored against a commit (named with its number); exports may be too
COMMIT_ROLES = ("wip", "preview")


def link_file(record, file_obj, *, exclusive=False):
    """
    Link a file to a Version or a Commit (both have a `files` M2M). Idempotent.
    With exclusive=True the file is first unlinked from every other version and
    commit, so it ends up on `record` only (used for exports, which live on at most
    one record at a time).
    """
    if exclusive:
        for manager in (file_obj.versions, file_obj.commits):
            stale = manager.all()
            if isinstance(record, manager.model):
                stale = stale.exclude(pk=record.pk)
            stale = list(stale)
            if stale:
                manager.remove(*stale)
    record.files.add(file_obj)


def link_commit_previews(version, commit):
    """Link the commit's active previews to the version. The same File rows: no copies."""
    previews = list(commit.files.filter(role="preview", deleted_at__isnull=True))
    for preview in previews:
        link_file(version, preview)


class CommitHasFilesError(Exception):
    """A commit with stored wip/preview files can't be deleted: they would be orphaned."""

    def __init__(self, files):
        self.files = files
        super().__init__("This commit still has wip or preview files; they would be orphaned.")


def delete_commit(commit):
    """
    Hard-delete a commit (Commit rows are not soft-deleted). Refused while it holds an
    active wip or preview file, since removing the M2M rows would leave those files
    reachable from nothing. Exports are task outputs and are just unlinked.
    The check runs under the same Commit-row lock the uploads take.
    """
    with transaction.atomic():
        locked = Commit.objects.select_for_update().get(pk=commit.pk)
        held = list(
            locked.files.filter(role__in=("wip", "preview"), deleted_at__isnull=True)
        )
        if held:
            raise CommitHasFilesError(held)
        locked.delete()


# Linked to a version without being part of what its publish finalized
ATTACHED_ROLES = ("master", "export", "preview")


def _active_publish_files(version):
    return version.files.filter(role="publish", deleted_at__isnull=True)


class CodedValidationError(ValidationError):
    """A ValidationError that carries a machine-readable `code` (views put it in the
    response body next to the plain message)."""

    code_name = "invalid"

    def __init__(self, message):
        super().__init__(message, code=self.code_name)


class InvalidCommitError(CodedValidationError):
    """The commit given to finalize_publish doesn't exist or belongs to another task."""

    code_name = "invalid_commit"


class UnknownFilesError(CodedValidationError):
    """finalize_publish was given file ids that don't exist."""

    code_name = "unknown_files"


class FilesNotReadyError(CodedValidationError):
    """The files are not all uploaded and copied, or there is not exactly one publish file."""

    code_name = "files_not_ready"


class CommitLinkedError(CodedValidationError):
    """The commit already belongs to another version."""

    code_name = "commit_linked"


def _resolve_commit(version, commit_id):
    if commit_id in (None, ""):
        return None
    try:
        commit_pk = uuid.UUID(str(commit_id))
    except ValueError:
        raise InvalidCommitError("commit_id is not a valid id.") from None
    commit = Commit.objects.filter(pk=commit_pk, task_id=version.task_id).first()
    if commit is None:
        raise InvalidCommitError("commit_id does not belong to this version's task.")
    return commit


class SourceMismatchError(Exception):
    """The publish file says it was made from something other than the commit's wip file."""


def _publish_source_check(files, commit):
    """
    Returns (publish_files, wip) for a finalize with a commit. A publish file whose
    source is set must be the commit's wip file (when the commit has one; with no
    wip file stored there is nothing to compare against). Raised before anything changes.
    """
    wip = commit.files.filter(role="wip", deleted_at__isnull=True).first()
    publishes = list(files.filter(role="publish", deleted_at__isnull=True))
    if wip is not None:
        for f in publishes:
            if f.source_id is not None and f.source_id != wip.pk:
                raise SourceMismatchError(
                    f"The publish file was made from another file, not this commit's wip file ({wip.pk})."
                )
    return publishes, wip


def _set_publish_source(publishes, wip):
    """An unset source on the publish file becomes the commit's wip file."""
    if wip is None:
        return
    for f in publishes:
        if f.source_id is None:
            f.source = wip
            f.save(update_fields=["source"])


def _link_commit(version, commit):
    """Record which commit this version was published from (idempotent)."""
    with transaction.atomic():
        commit = Commit.objects.select_for_update().get(pk=commit.pk)
        if commit.version_id not in (None, version.pk):
            raise CommitLinkedError("That commit is already linked to another version.")
        if commit.version_id is None:
            commit.version = version
            commit.save(update_fields=["version"])


def finalize_publish(version, file_ids, commit_id=None):
    """
    Links already-uploaded files to a reserved version, marks it complete and
    points the task's master at it. A version needs exactly one active publish
    file. Naturally idempotent -- a retried finalize with the same file set
    returns the current state instead of erroring.

    commit_id (optional) is the WIP commit the publish was made from: it must be
    one of this task's commits, and gets linked to the version in the same
    transaction as the completion. The commit's active previews are linked to the
    version too (same File rows, nothing copied); without a commit_id the version
    has no previews. The publish file's source must be that commit's wip file
    (SourceMismatchError otherwise); an unset one is set to it.
    """
    commit = _resolve_commit(version, commit_id)
    requested_ids = {str(fid) for fid in file_ids}
    files = File.objects.filter(id__in=file_ids)

    if files.count() != len(requested_ids):
        raise UnknownFilesError("One or more file_ids do not exist.")

    publishes = wip = None
    if commit is not None:
        publishes, wip = _publish_source_check(files, commit)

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
            if commit is not None:
                _set_publish_source(publishes, wip)
                _link_commit(version, commit)
                link_commit_previews(version, commit)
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
        raise FilesNotReadyError(
            f"All files must be fully uploaded before finalizing. Not ready: {[str(f.id) for f in not_ready]}"
        )

    publish_count = files.filter(role="publish", deleted_at__isnull=True).count()
    if publish_count != 1:
        raise FilesNotReadyError(
            f"A version needs exactly one publish file; got {publish_count}."
        )
    with transaction.atomic():
        # add, not set: previews/exports already linked to the version stay as they are
        version.files.add(*files)
        if _active_publish_files(version).count() != 1:
            raise FilesNotReadyError(
                "A version needs exactly one publish file; it would have "
                f"{_active_publish_files(version).count()}."
            )
        version.publish_status = "complete"
        version.save(update_fields=["publish_status"])
        point_master(version)
        if commit is not None:
            _set_publish_source(publishes, wip)
            _link_commit(version, commit)
            link_commit_previews(version, commit)

    return version


class PublishNotReadyError(Exception):
    """A manual master change was refused: the version can't be the master yet."""

    code = "version_not_ready"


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


CLIENT_PLATFORMS = ("windows", "linux", "darwin")


def client_root(platform):
    """The platform's storage root as configured, minus any trailing separator."""
    roots = settings.CLIENT_STORAGE_ROOTS
    if platform not in CLIENT_PLATFORMS or platform not in roots:
        raise ValidationError(
            f"platform must be one of: {', '.join(p for p in CLIENT_PLATFORMS if p in roots)}."
        )
    return roots[platform].rstrip("/\\")


def client_path(platform, *parts):
    """The platform's storage root followed by `parts` ('/'-separated pieces),
    written the way that platform does (backslashes on Windows)."""
    pieces = [client_root(platform)]
    for part in parts:
        pieces.extend(part.split("/"))
    return ("\\" if platform == "windows" else "/").join(pieces)


def client_absolute_path(project, path, platform):
    """
    The file as a client machine on `platform` sees it: that platform's storage root,
    then the project's root_dir, then the relative path. Windows gets backslashes.
    Display only: the server never reads this path.
    """
    return client_path(platform, project.root_dir, path)


def generate_path(version, role, ext, export_name="", suffix="", *, task=None, commit=None):
    """
    Thin wrapper over naming.resolve_path. All paths are relative to the project root_dir.

    Exports are version-free; they may belong to a version or a commit, never both.
    Resources are version-free too, and take neither (just the task and a suffix).
    WIP files and previews belong to a commit, which stands in for the version
    (version_number = commit.number) and fixes the task; a preview never takes a
    version. Every other role needs the version. `task` is only needed when there is
    no version; given more than one of version/task/commit, they must agree.
    """
    if role == "master":
        raise ValidationError("The master role is server-only and cannot be uploaded")
    if role in COMMIT_ROLES:
        if commit is None:
            raise ValidationError(f"A commit is required for the '{role}' role.")
        if role == "preview" and version is not None:
            raise ValidationError("A preview belongs to a commit, not a version.")
    elif commit is not None and role != "export":
        raise ValidationError(f"A commit does not apply to the '{role}' role.")
    if role == "export" and version is not None and commit is not None:
        raise ValidationError("An export takes a version or a commit, not both.")
    if version is None and task is None and commit is None:
        raise ValidationError("A version (or, for exports and resources, a task) is required.")
    if role == "resource" and (version is not None or commit is not None):
        raise ValidationError("A resource belongs to the task, not to a version or a commit.")
    if version is None and role not in ("export", "resource", *COMMIT_ROLES):
        raise ValidationError(f"A version is required for the '{role}' role.")
    task_ids = {
        x
        for x in (
            version.task_id if version is not None else None,
            task.pk if task is not None else None,
            commit.task_id if commit is not None else None,
        )
        if x is not None
    }
    if len(task_ids) != 1:
        raise ValidationError("The version, commit and task do not belong together.")
    (task_id,) = task_ids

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
        version_number=(
            None
            if role in ("export", "resource")
            else commit.number
            if role in COMMIT_ROLES
            else version.version
        ),
        export_name=export_name,
        suffix=suffix,
    )
