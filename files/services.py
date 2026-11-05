import dataclasses
import hashlib
import logging
import os
import uuid

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import IntegrityError, transaction

from core.fields import clean_name_part
from files.models import File, FileType
from files.storage import (
    ProductionPathError,
    get_production_path,
    get_staging_path,
    perform_copy,
    record_copy_status,
)
from files.tasks import copy_to_production
from tasks.models import Commit, Task, Version
from tasks.services import COMMIT_ROLES, generate_path, link_file

logger = logging.getLogger(__name__)


class PathConflictError(Exception):
    """An active file already occupies this project path with different content."""

    def __init__(self, existing_file):
        self.existing_file = existing_file
        super().__init__(
            f"A different file already exists at '{existing_file.path}' in this project."
        )


class WipStorageDisabledError(Exception):
    """The project doesn't keep WIP files on the server (Project.store_wip is off)."""


class WipExistsError(Exception):
    """The commit already has its (single) wip file."""

    def __init__(self, existing_file):
        self.existing_file = existing_file
        super().__init__("This commit already has a wip file.")


class PublishExistsError(Exception):
    """The version already has its (single) publish file."""

    def __init__(self, existing_file):
        self.existing_file = existing_file
        super().__init__("This version already has a publish file.")


def _write_and_hash(uploaded_file, dest_path):
    hasher = hashlib.sha256()
    # Chunking keeps memory flat regardless of file size

    with open(dest_path, "wb") as dest:
        for chunk in uploaded_file.chunks():
            dest.write(chunk)
            hasher.update(chunk)

    return hasher.hexdigest()


def run_copy_inline(file_obj, expected_hash=None):
    """
    Copy a file into its project folder now and record the outcome. Works on the
    current row, not the instance it was queued with, and does nothing if the row
    no longer holds the content (hash) the copy was queued for.
    """
    expected_hash = expected_hash or file_obj.hash
    try:
        result = perform_copy(file_obj.id, expected_hash)
    except (ProductionPathError, OSError):
        logger.exception("Inline copy failed for file %s", file_obj.id)
        if record_copy_status(file_obj.id, expected_hash, "copy_failed"):
            file_obj.save_status = "copy_failed"
    else:
        if result == "copied":
            file_obj.save_status = "copy_successful"


def dispatch_copy(file_obj):
    """Start the copy once the file row is committed, for the content it holds now."""
    mode = settings.FILE_COPY_MODE
    file_id, expected_hash = file_obj.id, file_obj.hash
    if mode == "celery":
        transaction.on_commit(lambda: copy_to_production.delay(file_id, expected_hash))
    elif mode == "inline":
        transaction.on_commit(lambda: run_copy_inline(file_obj, expected_hash))
    else:
        raise ImproperlyConfigured(
            f"FILE_COPY_MODE must be 'inline' or 'celery', not {mode!r}"
        )


def _check_source(source, project):
    if source.deleted_at is not None:
        raise ValidationError("The source file has been deleted.")
    if source.project_id != project.id:
        raise ValidationError("The source file belongs to a different project.")


def _creates_cycle(file_obj, source):
    """True if file_obj is source or already an ancestor of it (source -> ... -> file_obj)."""
    seen = set()
    node = source
    while node is not None and node.pk not in seen:
        if node.pk == file_obj.pk:
            return True
        seen.add(node.pk)
        node = node.source
    return False


def _active_wip_file(commit):
    return commit.files.filter(role="wip", deleted_at__isnull=True).first()


def _active_files_at(project, path):
    return File.objects.filter(project=project, path=path, deleted_at__isnull=True)


def _stage(uploaded_file, declared_hash):
    """Write the upload to a fresh staging key, verifying the declared hash."""
    storage_key = uuid.uuid4()
    staging_path = get_staging_path(storage_key)
    os.makedirs(os.path.dirname(staging_path), exist_ok=True)
    actual_hash = _write_and_hash(uploaded_file, staging_path)
    if actual_hash != declared_hash:
        os.remove(staging_path)
        raise ValidationError("Uploaded file has does not match the declared hash.")
    return storage_key, staging_path, actual_hash


def _discard(path):
    try:
        os.remove(path)
    except OSError:
        pass


def upload_file(
    *,
    uploaded_file,
    role,
    file_type_name,
    declared_hash,
    user,
    version=None,
    task=None,
    commit=None,
    source=None,
    export_name=None,
    suffix=None,
):
    """
    Store an upload and queue its copy. Returns (file, outcome) where outcome is
    "created", "updated" (an export rewritten in place) or "unchanged" (identical
    bytes were already there).

    The file's task comes from the version, commit or task (those given must agree).
    Exports need a task, or a version or a commit (not both) to be linked to; wip
    files and previews need a commit (which stands in for the version and fixes the
    task); every other role needs a version. A commit holds exactly one wip file,
    plus any exports and previews.

    `source` (optional, any role) is the file this one was created from: the scene
    that was open for a wip save, the wip file a publish came from, and so on. It
    must be an active file of the same project; `source.derived` lists what was made
    from a file. (A master's source is set by the server, never here.)
    """
    file_type = FileType.objects.filter(
        name=file_type_name, deleted_at__isnull=True
    ).first()
    if not file_type:
        raise ValidationError(f"Unknown file type: {file_type_name}")

    ext = os.path.splitext(uploaded_file.name or "")[1].lstrip(".").lower()
    if ext not in file_type.extensions:
        raise ValidationError(
            f"unsupported extension '{ext}' for file type '{file_type.name}'"
        )

    if version is None and task is None and commit is None:
        raise ValidationError("A version (or, for exports, a task) is required.")
    if version is not None and task is not None and version.task_id != task.pk:
        raise ValidationError("The version does not belong to the task.")
    if commit is not None and task is not None and commit.task_id != task.pk:
        raise ValidationError("The commit does not belong to the task.")
    if task is None:
        task = version.task if version is not None else commit.task

    export_name = clean_name_part(export_name, "export_name")
    suffix = clean_name_part(suffix, "suffix")
    # validates the role/record combination before anything else happens
    path_info = generate_path(
        version,
        role=role,
        ext=ext,
        export_name=export_name,
        suffix=suffix,
        task=task,
        commit=commit,
    )
    project = task.project
    path = path_info["path"]

    if source is not None:
        _check_source(source, project)

    if role == "wip" and not project.store_wip:
        raise WipStorageDisabledError("This project does not store WIP files on the server.")

    if role == "export":
        return _upload_export(
            uploaded_file=uploaded_file,
            record=version if version is not None else commit,
            task=task,
            project=project,
            path_info=path_info,
            file_type=file_type,
            declared_hash=declared_hash,
            export_name=export_name,
            suffix=suffix,
            user=user,
            source=source,
        )

    same_path = _active_files_at(project, path)
    existing = same_path.filter(hash=declared_hash, upload_status="uploaded").first()
    # same bytes already stored at this path: nothing to do
    if existing:
        return existing, "unchanged"
    conflict = same_path.first()
    if conflict:
        raise PathConflictError(conflict)

    storage_key, staging_path, actual_hash = _stage(uploaded_file, declared_hash)

    # what the file is linked to: a commit for wip/preview, the version otherwise
    record = commit if role in COMMIT_ROLES else version
    deduped = None
    try:
        with transaction.atomic():
            if role == "publish":
                # lock the version so two publish uploads can't both pass the check
                Version.objects.select_for_update().get(pk=version.pk)
                already = version.files.filter(
                    role="publish", deleted_at__isnull=True
                ).first()
                if already:
                    raise PublishExistsError(already)
            elif role in COMMIT_ROLES:
                # lock the commit: one wip file each, and delete_commit can't slip in
                # between the check and the link
                locked_commit = Commit.objects.select_for_update().get(pk=commit.pk)
                already = _active_wip_file(commit) if role == "wip" else None
                if already and already.path == path and already.hash == actual_hash:
                    deduped = already  # an identical upload won while we were staging
                elif already:
                    raise WipExistsError(already)
            if deduped is None:
                file_obj = File.objects.create(
                    name=path_info["name"],
                    path=path,
                    storage_key=storage_key,
                    size=os.path.getsize(staging_path),
                    hash=actual_hash,
                    type=file_type,
                    role=role,
                    suffix=suffix,
                    export_name=export_name,
                    storage_mode="server",
                    upload_status="uploaded",
                    save_status="pending",
                    project=project,
                    task=task,
                    source=source,
                    uploaded_by=user,
                )
                link_file(record, file_obj)
                if role == "preview" and locked_commit.version_id is not None:
                    # the commit is already published: its preview goes on the version too
                    link_file(locked_commit.version, file_obj)
    except (PublishExistsError, WipExistsError):
        os.remove(staging_path)
        raise
    except IntegrityError:
        # lost a race for this (project, path), or for this commit's single wip file
        os.remove(staging_path)
        winner = _active_files_at(project, path).first()
        if winner is None:
            already = _active_wip_file(commit) if role == "wip" else None
            if already is None:
                raise
            raise WipExistsError(already) from None
        raise PathConflictError(winner) from None

    if deduped is not None:
        _discard(staging_path)
        return deduped, "unchanged"
    dispatch_copy(file_obj)
    return file_obj, "created"


def _link_export(file_obj, record):
    """An export given a version or a commit is linked to that record only."""
    if record is None:
        return
    link_file(record, file_obj, exclusive=True)


def _upload_export(
    *,
    uploaded_file,
    record,
    task,
    project,
    path_info,
    file_type,
    declared_hash,
    export_name,
    suffix,
    user,
    source=None,
):
    """
    Exports have one file per (project, path): a re-export rewrites that row in
    place (new bytes, same id) instead of making a new one. All decisions are made
    under a lock on the Task row, so concurrent re-exports serialise; the bytes are
    staged before taking it so a big upload doesn't hold the lock.
    """
    path = path_info["path"]

    def current_export():
        current = _active_files_at(project, path).first()
        if current is not None and (current.role != "export" or current.task_id != task.pk):
            raise PathConflictError(current)  # something else lives at this path
        return current

    def same_bytes(current):
        return (
            current is not None
            and current.hash == declared_hash
            and current.upload_status == "uploaded"
        )

    # identical bytes already there: no staging, no copy
    with transaction.atomic():
        Task.objects.select_for_update().get(pk=task.pk)
        current = current_export()
        if same_bytes(current):
            _link_export(current, record)
            return current, "unchanged"

    storage_key, staging_path, actual_hash = _stage(uploaded_file, declared_hash)

    try:
        with transaction.atomic():
            Task.objects.select_for_update().get(pk=task.pk)
            current = current_export()
            if same_bytes(current):  # an identical upload won while we were staging
                _discard(staging_path)
                _link_export(current, record)
                return current, "unchanged"

            fields = dict(
                name=path_info["name"],
                storage_key=storage_key,
                size=os.path.getsize(staging_path),
                hash=actual_hash,
                type=file_type,
                suffix=suffix,
                export_name=export_name,
                upload_status="uploaded",
                save_status="pending",
                uploaded_by=user,
            )
            if current is None:
                file_obj = File.objects.create(
                    path=path,
                    role="export",
                    storage_mode="server",
                    project=project,
                    task=task,
                    source=source,
                    **fields,
                )
                outcome = "created"
            else:
                old_staging = get_staging_path(current.storage_key)
                if source is not None:
                    # a re-export from another scene updates its origin; none given
                    # leaves the recorded one alone
                    if _creates_cycle(current, source):
                        raise ValidationError("A file cannot be derived from itself.")
                    current.source = source
                for name, value in fields.items():
                    setattr(current, name, value)
                current.save()
                file_obj = current
                outcome = "updated"
                # the old bytes are superseded; their copy (if any) will skip itself
                transaction.on_commit(lambda: _discard(old_staging))
            _link_export(file_obj, record)
    except IntegrityError:
        _discard(staging_path)
        winner = _active_files_at(project, path).first()
        if winner is None:
            raise
        raise PathConflictError(winner) from None
    except BaseException:
        _discard(staging_path)
        raise

    dispatch_copy(file_obj)
    return file_obj, outcome


@dataclasses.dataclass
class PruneResult:
    files: list = dataclasses.field(default_factory=list)  # pruned (or, on a dry run, would-be)
    errors: list = dataclasses.field(default_factory=list)  # (file, reason): left in place

    @property
    def bytes(self):
        return sum(f.size or 0 for f in self.files)


def prune_wip_files(keep, *, project=None, dry_run=False):
    """
    Drop old WIP files and previews, per task. The latest `keep` commits and every
    commit linked to a version are kept, with all their files (so a published
    commit's previews survive). For the other commits the wip file and previews
    are removed from disk and soft-deleted; exports are never pruned, and neither
    is a file that is also on a kept commit or on a version. Commit rows are never
    touched. A file already missing from disk is fine; one that can't be removed
    (or whose path can't be resolved) is left as it is, with its row, and reported
    in `errors`.
    """
    result = PruneResult()
    pruned = File.objects.filter(
        role__in=("wip", "preview"), commits__isnull=False, deleted_at__isnull=True
    )
    if project is not None:
        pruned = pruned.filter(project=project)

    for task_id in pruned.values_list("task_id", flat=True).distinct():
        commits = list(
            Commit.objects.filter(task_id=task_id)
            .order_by("-number")
            .values_list("id", "version_id")
        )
        kept = {cid for cid, _ in commits[:keep]} | {cid for cid, vid in commits if vid}
        doomed = (
            pruned.filter(task_id=task_id)
            .exclude(commits__in=kept)
            .exclude(versions__isnull=False)
            .select_related("project")
            .distinct()
            .order_by("created_at", "id")
        )
        for file_obj in doomed:
            if dry_run:
                result.files.append(file_obj)
                continue
            try:
                os.remove(get_production_path(file_obj))
            except FileNotFoundError:
                pass  # nothing on disk to remove
            except (ProductionPathError, OSError) as exc:
                result.errors.append((file_obj, str(exc)))
                continue
            file_obj.soft_delete()
            result.files.append(file_obj)
    return result
