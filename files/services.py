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
    copy_into_place,
    get_copy_source,
    get_production_path,
    get_staging_path,
    load_for_copy,
    record_copy_status,
)
from files.tasks import copy_to_production
from tasks.models import Task, Version
from tasks.services import generate_path

logger = logging.getLogger(__name__)


class PathConflictError(Exception):
    """An active file already occupies this project path with different content."""

    def __init__(self, existing_file):
        self.existing_file = existing_file
        super().__init__(
            f"A different file already exists at '{existing_file.path}' in this project."
        )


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
    # The row stays locked while the bytes are written, so an in-place update of the
    # same file (a re-export) waits instead of racing this copy to the destination.
    with transaction.atomic():
        current = load_for_copy(file_obj.id, expected_hash, lock=True)
        if current is None or current.save_status == "copy_successful":
            return
        try:
            dest = get_production_path(current)
            copy_into_place(get_copy_source(current, dest), dest, expected_hash)
        except (ProductionPathError, OSError):
            logger.exception("Inline copy failed for file %s", file_obj.id)
            outcome = "copy_failed"
        else:
            outcome = "copy_successful"
        if record_copy_status(file_obj.id, expected_hash, outcome):
            file_obj.save_status = outcome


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
    export_name=None,
    suffix=None,
):
    """
    Store an upload and queue its copy. Returns (file, outcome) where outcome is
    "created", "updated" (an export rewritten in place) or "unchanged" (identical
    bytes were already there).

    The file's task comes from the version or the task (both given must agree).
    Exports are version-free and need a task; every other role needs a version.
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

    if version is None and task is None:
        raise ValidationError("A version (or, for exports, a task) is required.")
    if version is not None and task is not None and version.task_id != task.pk:
        raise ValidationError("The version does not belong to the task.")
    task = task if task is not None else version.task

    export_name = clean_name_part(export_name, "export_name")
    suffix = clean_name_part(suffix, "suffix")
    path_info = generate_path(
        version, role=role, ext=ext, export_name=export_name, suffix=suffix, task=task
    )
    project = task.project
    path = path_info["path"]

    if role == "export":
        return _upload_export(
            uploaded_file=uploaded_file,
            version=version,
            task=task,
            project=project,
            path_info=path_info,
            file_type=file_type,
            declared_hash=declared_hash,
            export_name=export_name,
            suffix=suffix,
            user=user,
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
                uploaded_by=user,
            )
            version.files.add(file_obj)
    except PublishExistsError:
        os.remove(staging_path)
        raise
    except IntegrityError:
        # lost a race for this (project, path)
        os.remove(staging_path)
        winner = _active_files_at(project, path).first()
        if winner is None:
            raise
        raise PathConflictError(winner) from None

    dispatch_copy(file_obj)
    return file_obj, "created"


def _link_export(file_obj, version):
    """An export given a version is linked to that version only."""
    if version is None:
        return
    stale = file_obj.versions.exclude(pk=version.pk)
    if stale.exists():
        file_obj.versions.remove(*stale)
    version.files.add(file_obj)


def _upload_export(
    *,
    uploaded_file,
    version,
    task,
    project,
    path_info,
    file_type,
    declared_hash,
    export_name,
    suffix,
    user,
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
            _link_export(current, version)
            return current, "unchanged"

    storage_key, staging_path, actual_hash = _stage(uploaded_file, declared_hash)

    try:
        with transaction.atomic():
            Task.objects.select_for_update().get(pk=task.pk)
            current = current_export()
            if same_bytes(current):  # an identical upload won while we were staging
                _discard(staging_path)
                _link_export(current, version)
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
                    **fields,
                )
                outcome = "created"
            else:
                old_staging = get_staging_path(current.storage_key)
                for name, value in fields.items():
                    setattr(current, name, value)
                current.save()
                file_obj = current
                outcome = "updated"
                # the old bytes are superseded; their copy (if any) will skip itself
                transaction.on_commit(lambda: _discard(old_staging))
            _link_export(file_obj, version)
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
