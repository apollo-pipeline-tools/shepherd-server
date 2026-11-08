import hashlib
import os
import secrets
import logging
import shutil
import uuid

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from naming import NamingError
from naming.service import safe_join

logger = logging.getLogger(__name__)


class CopyError(OSError):
    """A copy into the project folder failed; the message always names the destination."""


class HashMismatchError(CopyError):
    """A copy did not hash to what was expected."""


class ProductionPathError(Exception):
    """The file's production location can't be worked out. Retrying won't help."""


def get_staging_path(storage_key):
    key = str(storage_key)
    return os.path.join(settings.FILE_STAGING_ROOT, key[:2], key)


def get_production_path(file_obj):
    """
    Absolute destination on the server: SERVER_STORAGE_ROOT / project.root_dir /
    file.path. The one place a disk path is built (copy, master, prune); the result
    must stay inside the project folder, which must stay inside the storage root.
    """
    project = file_obj.project
    if project is None:
        raise ProductionPathError(
            f"File {file_obj.id} has no project, so its destination is unknown"
        )
    try:
        if not project.root_dir:
            raise ProductionPathError(f"Project {project.code} has no root_dir")
        project_root = safe_join(settings.SERVER_STORAGE_ROOT, project.root_dir)
        return safe_join(project_root, file_obj.path)
    except NamingError as exc:
        raise ProductionPathError(str(exc)) from exc


PROBE_NAME = ".shepherd_probe"
STAGING_DIR_NAME = "_staging"  # (a project folder can't start with "_", so no clash)


def ensure_probe():
    """
    The token in SERVER_STORAGE_ROOT/.shepherd_probe, created (once) if missing. A
    client that can read the file at the share path knows it has the right share.
    Written to a temp file and hard-linked into place, so a concurrent first call
    never sees a half-written token and the first writer wins.
    """
    root = settings.SERVER_STORAGE_ROOT
    probe = os.path.join(root, PROBE_NAME)
    os.makedirs(root, exist_ok=True)
    if not os.path.exists(probe):
        tmp = os.path.join(root, f"{PROBE_NAME}.{uuid.uuid4().hex}.tmp")
        with open(tmp, "w") as fh:
            fh.write(secrets.token_hex(16))
        try:
            os.link(tmp, probe)
        except FileExistsError:
            pass  # another request created it first
        except OSError:
            # no hard links here (some network and container filesystems): move the
            # temp file in instead, unless someone else got there first
            if not os.path.exists(probe):
                os.replace(tmp, probe)
        finally:
            _remove(tmp)
    with open(probe) as fh:
        return fh.read().strip()


def transfer_tmp_location():
    mode = settings.TRANSFER_TMP_LOCATION
    if mode not in ("inplace", "staging"):
        raise ImproperlyConfigured(
            f"TRANSFER_TMP_LOCATION must be 'inplace' or 'staging', not {mode!r}"
        )
    return mode


def ensure_staging_dir():
    path = os.path.join(settings.SERVER_STORAGE_ROOT, STAGING_DIR_NAME)
    os.makedirs(path, exist_ok=True)
    return path


def get_transfer_tmp_dir(final_dir):
    """Where a client's temp file for a file going into `final_dir` lives: next to
    it (inplace) or flat in SERVER_STORAGE_ROOT/_staging."""
    if transfer_tmp_location() == "staging":
        return os.path.join(settings.SERVER_STORAGE_ROOT, STAGING_DIR_NAME)
    return final_dir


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


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def copy_to_temp(src_abs, dest_abs, expected_hash):
    """
    Copy src to a uniquely named .tmp file in dest's folder and verify its sha256.
    Returns the temp path; the caller swaps it into place or removes it. Leaves
    nothing behind on failure. Raises CopyError naming dest_abs.
    """
    tmp_abs = f"{dest_abs}.{uuid.uuid4().hex}.tmp"  # unique, so concurrent copies to one dest never share it
    try:
        os.makedirs(os.path.dirname(dest_abs), exist_ok=True)
        shutil.copy2(src_abs, tmp_abs)
        actual = sha256_of(tmp_abs)
        if actual != expected_hash:
            raise HashMismatchError(
                f"Hash mismatch copying to {dest_abs}: expected {expected_hash}, got {actual}"
            )
    except BaseException as exc:
        _remove(tmp_abs)
        if isinstance(exc, OSError) and not isinstance(exc, CopyError):
            raise CopyError(f"Could not copy {src_abs} to {dest_abs}: {exc}") from exc
        raise
    return tmp_abs


def swap_into_place(tmp_abs, dest_abs):
    """os.replace: atomic on one filesystem, overwrites an existing file."""
    try:
        os.replace(tmp_abs, dest_abs)
    except OSError as exc:
        _remove(tmp_abs)
        raise CopyError(f"Could not move {tmp_abs} into place at {dest_abs}: {exc}") from exc


def copy_into_place(src_abs, dest_abs, expected_hash):
    """copy_to_temp + swap_into_place, for callers with no database row to re-check."""
    swap_into_place(copy_to_temp(src_abs, dest_abs, expected_hash), dest_abs)


def perform_copy(file_id, expected_hash):
    """
    Copy a file's bytes to its production path, for the content (hash) the copy was
    queued with. Returns "copied", "skipped" (already copied) or "superseded".

    The slow part, writing the temp file, holds no transaction and no lock. Only the
    final swap does: the row is locked, re-checked, and the temp moved into place
    and the status recorded inside that short transaction. So the destination only
    ever receives bytes the row still describes, and a rewrite of the row (a
    re-export) is never blocked for the length of a copy.

    Raises ProductionPathError / OSError on failure; callers record copy_failed.
    """
    from django.db import transaction

    file_obj = load_for_copy(file_id, expected_hash)
    if file_obj is None:
        return "superseded"
    if file_obj.save_status == "copy_successful":
        return "skipped"  # duplicate trigger is a no-op, not an error

    dest = get_production_path(file_obj)
    tmp = copy_to_temp(get_copy_source(file_obj, dest), dest, expected_hash)
    try:
        with transaction.atomic():
            if load_for_copy(file_id, expected_hash, lock=True) is None:
                _remove(tmp)
                return "superseded"  # (load_for_copy logged it)
            swap_into_place(tmp, dest)
            record_copy_status(file_id, expected_hash, "copy_successful")
    except BaseException:
        _remove(tmp)  # no-op after a successful swap
        raise
    return "copied"


def load_for_copy(file_id, expected_hash, *, lock=False):
    """
    The current row for a queued copy, or None when it is gone, deleted, or its
    content has changed since the copy was queued (a newer copy owns it now).

    lock=True (inside transaction.atomic) takes the row lock, so the check and what
    follows it in the same transaction see a row nobody else is rewriting.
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
