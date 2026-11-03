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
)
from files.tasks import copy_to_production
from tasks.models import Version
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


def run_copy_inline(file_obj):
    """Copy a staged file into its project folder now and record the outcome."""
    if file_obj.save_status == "copy_successful":
        return
    try:
        dest = get_production_path(file_obj)
        copy_into_place(get_copy_source(file_obj, dest), dest, file_obj.hash)
    except (ProductionPathError, OSError):
        logger.exception("Inline copy failed for file %s", file_obj.id)
        file_obj.save_status = "copy_failed"
    else:
        file_obj.save_status = "copy_successful"
    file_obj.save(update_fields=["save_status"])


def dispatch_copy(file_obj):
    """Start the staging -> production copy once the file row is committed."""
    mode = settings.FILE_COPY_MODE
    if mode == "celery":
        transaction.on_commit(lambda: copy_to_production.delay(file_obj.id))
    elif mode == "inline":
        transaction.on_commit(lambda: run_copy_inline(file_obj))
    else:
        raise ImproperlyConfigured(
            f"FILE_COPY_MODE must be 'inline' or 'celery', not {mode!r}"
        )


def _active_files_at(project, path):
    return File.objects.filter(project=project, path=path, deleted_at__isnull=True)


def upload_file(
    *,
    uploaded_file,
    version,
    role,
    file_type_name,
    declared_hash,
    user,
    export_name=None,
    suffix=None,
) -> File:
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

    export_name = clean_name_part(export_name, "export_name")
    suffix = clean_name_part(suffix, "suffix")
    path_info = generate_path(
        version, role=role, ext=ext, export_name=export_name, suffix=suffix
    )
    project = version.task.project
    path = path_info["path"]

    same_path = _active_files_at(project, path)
    existing = same_path.filter(hash=declared_hash, upload_status="uploaded").first()
    # same bytes already stored at this path: nothing to do
    if existing:
        return existing
    conflict = same_path.first()
    if conflict:
        raise PathConflictError(conflict)

    storage_key = uuid.uuid4()
    staging_path = get_staging_path(storage_key)
    os.makedirs(os.path.dirname(staging_path), exist_ok=True)

    actual_hash = _write_and_hash(uploaded_file, staging_path)
    if actual_hash != declared_hash:
        os.remove(staging_path)
        raise ValidationError("Uploaded file has does not match the declared hash.")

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
                task=version.task,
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
    return file_obj
