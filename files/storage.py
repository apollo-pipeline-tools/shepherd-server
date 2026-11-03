import hashlib
import os
import logging
import shutil
import uuid

from django.conf import settings

from naming import NamingError
from naming.service import safe_join

logger = logging.getLogger(__name__)


class CopyError(OSError):
    """A copy into the project folder failed; the message always names the destination."""


class ProductionPathError(Exception):
    """The file's production location can't be worked out. Retrying won't help."""


def get_staging_path(storage_key):
    key = str(storage_key)
    return os.path.join(settings.FILE_STAGING_ROOT, key[:2], key)


def get_production_path(file_obj):
    """Absolute destination: the project's root_dir plus the file's relative path."""
    project = file_obj.project
    if project is None:
        raise ProductionPathError(
            f"File {file_obj.id} has no project, so its destination is unknown"
        )
    try:
        return safe_join(project.root_dir, file_obj.path)
    except NamingError as exc:
        raise ProductionPathError(str(exc)) from exc


def get_copy_source(file_obj, dest_abs):
    """
    Where the bytes come from: a master is copied from its source publish file's
    production location, everything else from staging. A master whose source is
    missing or not yet copied can't be copied (and retrying won't change that).
    """
    if file_obj.role != "master":
        return get_staging_path(file_obj.storage_key)
    source = file_obj.source
    if source is None or source.save_status != "copy_successful":
        raise ProductionPathError(
            f"Cannot copy master to {dest_abs}: its source publish file is missing "
            "or has not been copied to production"
        )
    return get_production_path(source)


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_into_place(src_abs, dest_abs, expected_hash):
    """
    Copy src to dest via a uniquely named .tmp file in dest's folder, verify the sha256, then
    os.replace it into position (atomic on one filesystem; overwrites an existing
    file). Leaves no .tmp behind on failure. Raises CopyError naming dest_abs.
    """
    tmp_abs = f"{dest_abs}.{uuid.uuid4().hex}.tmp"  # unique, so concurrent copies to one dest never share it
    try:
        os.makedirs(os.path.dirname(dest_abs), exist_ok=True)
        shutil.copy2(src_abs, tmp_abs)
        actual = sha256_of(tmp_abs)
        if actual != expected_hash:
            raise CopyError(
                f"Hash mismatch copying to {dest_abs}: expected {expected_hash}, got {actual}"
            )
        os.replace(tmp_abs, dest_abs)
    except BaseException as exc:
        try:
            os.remove(tmp_abs)
        except OSError:
            pass
        if isinstance(exc, OSError) and not isinstance(exc, CopyError):
            raise CopyError(f"Could not copy {src_abs} to {dest_abs}: {exc}") from exc
        raise


def load_for_copy(file_id, expected_hash, *, lock=False):
    """
    The current row for a queued copy, or None when it is gone, deleted, or its
    content has changed since the copy was queued (a newer copy owns it now).

    lock=True (inside transaction.atomic) takes the row lock, so the content can't
    change under a copy in progress: anything that rewrites the row waits for it.
    """
    from files.models import File

    qs = File.objects.select_related("project", "source__project")
    if lock:
        qs = qs.select_for_update(of=("self",))  # not the nullable joins
    file_obj = qs.filter(id=file_id, deleted_at__isnull=True).first()
    if file_obj is None or file_obj.hash != expected_hash:
        logger.info("Copy of file %s superseded; skipping", file_id)
        return None
    return file_obj


def record_copy_status(file_id, expected_hash, status):
    """
    Write save_status only if the row still holds the content this copy was for.
    One conditional UPDATE, so a stale copy can't overwrite a newer one's status.
    """
    from files.models import File

    updated = File.objects.filter(
        id=file_id, hash=expected_hash, deleted_at__isnull=True
    ).update(save_status=status)
    if not updated:
        logger.info("Copy of file %s superseded; status not recorded", file_id)
    return bool(updated)
