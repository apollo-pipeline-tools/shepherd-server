import dataclasses
import hashlib
import logging
import os
import posixpath
import re
import stat
import time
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
    get_transfer_tmp_dir,
    perform_copy,
    record_copy_status,
    sha256_of,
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


def stage_blob(uploaded_file, declared_hash):
    """
    Write an upload to FILE_STAGING_ROOT under a fresh key, hashing as it writes, for
    a later register (no database row). Returns (staging_key, size, hash). A hash
    other than the declared one deletes the blob and raises
    VerificationFailedError("hash").
    """
    if not declared_hash:
        raise ValidationError({"hash": ["This field is required."]})
    key = uuid.uuid4()
    path = get_staging_path(key)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        actual = _write_and_hash(uploaded_file, path)
        if actual != declared_hash:
            raise VerificationFailedError(
                "hash", f"Uploaded bytes hash to {actual}, declared {declared_hash}."
            )
        return key, os.path.getsize(path), actual
    except BaseException:
        _discard(path)
        raise


def _discard(path):
    try:
        os.remove(path)
    except OSError:
        pass


@dataclasses.dataclass
class UploadPlan:
    """What is being stored and where, settled before any bytes move."""

    role: str
    file_type: FileType
    task: Task
    project: object
    version: object
    commit: object
    source: object
    path_info: dict
    export_name: str
    suffix: str

    @property
    def path(self):
        return self.path_info["path"]

    @property
    def record(self):
        """What the file is linked to: a commit for wip/preview, the version otherwise
        (an export: whichever it was given, or neither; a resource: nothing)."""
        if self.role in COMMIT_ROLES:
            return self.commit
        if self.role == "export":
            return self.version if self.version is not None else self.commit
        if self.role == "resource":
            return None  # belongs to the task alone
        return self.version


def plan_upload(
    *,
    filename,
    role,
    file_type_name,
    version=None,
    task=None,
    commit=None,
    source=None,
    export_name=None,
    suffix=None,
):
    """
    The validation and path-building shared by upload and register: file type and
    extension (taken from `filename`), the version/commit/task agreeing with each
    other, export_name and suffix, the role rules and the relative path (via
    generate_path), the source file, and the project's WIP setting. Moves no bytes
    and writes nothing.
    """
    file_type = FileType.objects.filter(
        name=file_type_name, deleted_at__isnull=True
    ).first()
    if not file_type:
        raise ValidationError(f"Unknown file type: {file_type_name}")

    ext = os.path.splitext(filename or "")[1].lstrip(".").lower()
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

    if source is not None:
        _check_source(source, project)

    if role == "wip" and not project.store_wip:
        raise WipStorageDisabledError("This project does not store WIP files on the server.")

    return UploadPlan(
        role=role,
        file_type=file_type,
        task=task,
        project=project,
        version=version,
        commit=commit,
        source=source,
        path_info=path_info,
        export_name=export_name,
        suffix=suffix,
    )


class _UploadIntake:
    """Where the bytes come from for an upload: written to staging, copied later."""

    save_status = "pending"

    def __init__(self, uploaded_file, declared_hash):
        self.uploaded_file = uploaded_file
        self.declared_hash = declared_hash
        self.staging_path = None

    def stage(self):
        """(storage_key, size, hash) of the bytes now held; raises if they are bad."""
        storage_key, self.staging_path, actual_hash = _stage(
            self.uploaded_file, self.declared_hash
        )
        return storage_key, os.path.getsize(self.staging_path), actual_hash

    def discard(self):
        if self.staging_path:
            _discard(self.staging_path)

    def place(self, plan):
        """Nothing to do: the copy to the production path is dispatched afterwards."""

    def finish(self, plan, file_obj):
        dispatch_copy(file_obj)


def _store(plan, *, declared_hash, user, intake):
    """
    The decisions shared by upload and register, however the bytes arrive: dedup,
    path conflicts, the version/commit/task locks, and creating (or, for exports,
    rewriting in place) the File row. Returns (file, outcome) as upload_file does.

    `intake` supplies the bytes: stage() before the locks (and verifies them),
    place() as the last step inside the locks, finish(file) once committed, and
    discard() for anything left over when this gives up.
    """
    role, project, path, task = plan.role, plan.project, plan.path, plan.task
    if role == "export":
        return _store_export(plan, declared_hash=declared_hash, user=user, intake=intake)

    same_path = _active_files_at(project, path)
    existing = same_path.filter(hash=declared_hash, upload_status="uploaded").first()
    # same bytes already stored at this path: nothing to do
    if existing:
        return existing, "unchanged"
    conflict = same_path.first()
    if conflict:
        raise PathConflictError(conflict)

    storage_key, size, actual_hash = intake.stage()

    version, commit = plan.version, plan.commit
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
                    name=plan.path_info["name"],
                    path=path,
                    storage_key=storage_key,
                    size=size,
                    hash=actual_hash,
                    type=plan.file_type,
                    role=role,
                    suffix=plan.suffix,
                    export_name=plan.export_name,
                    storage_mode="server",
                    upload_status="uploaded",
                    save_status=intake.save_status,
                    project=project,
                    task=task,
                    source=plan.source,
                    uploaded_by=user,
                )
                if plan.record is not None:
                    link_file(plan.record, file_obj)
                if role == "preview" and locked_commit.version_id is not None:
                    # the commit is already published: its preview goes on the version too
                    link_file(locked_commit.version, file_obj)
                intake.place(plan)  # last, so a failure rolls the row back
    except (PublishExistsError, WipExistsError):
        intake.discard()
        raise
    except IntegrityError:
        # lost a race for this (project, path), or for this commit's single wip file
        intake.discard()
        winner = _active_files_at(project, path).first()
        if winner is None:
            already = _active_wip_file(commit) if role == "wip" else None
            if already is None:
                raise
            raise WipExistsError(already) from None
        raise PathConflictError(winner) from None

    if deduped is not None:
        intake.discard()
        return deduped, "unchanged"
    intake.finish(plan, file_obj)
    return file_obj, "created"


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
    plan = plan_upload(
        filename=uploaded_file.name,
        role=role,
        file_type_name=file_type_name,
        version=version,
        task=task,
        commit=commit,
        source=source,
        export_name=export_name,
        suffix=suffix,
    )
    return _store(
        plan,
        declared_hash=declared_hash,
        user=user,
        intake=_UploadIntake(uploaded_file, declared_hash),
    )


def _link_export(file_obj, record):
    """An export given a version or a commit is linked to that record only."""
    if record is None:
        return
    link_file(record, file_obj, exclusive=True)


def _store_export(plan, *, declared_hash, user, intake):
    """
    Exports have one file per (project, path): a re-export rewrites that row in
    place (new bytes, same id) instead of making a new one. All decisions are made
    under a lock on the Task row, so concurrent re-exports serialise; the bytes are
    staged before taking it so a big upload doesn't hold the lock.
    """
    task, project, path, record = plan.task, plan.project, plan.path, plan.record

    def current_export():
        # one active export per (task, export_name) across kinds: a bundle by this
        # name blocks a single-file export (and the reverse, see files/bundles.py)
        bundle = File.objects.filter(
            task=task, role="export", kind="bundle",
            export_name=plan.export_name, deleted_at__isnull=True,
        ).first()
        if bundle is not None:
            raise PathConflictError(bundle)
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

    storage_key, size, actual_hash = intake.stage()

    try:
        with transaction.atomic():
            Task.objects.select_for_update().get(pk=task.pk)
            current = current_export()
            if same_bytes(current):  # an identical upload won while we were staging
                intake.discard()
                _link_export(current, record)
                return current, "unchanged"

            fields = dict(
                name=plan.path_info["name"],
                storage_key=storage_key,
                size=size,
                hash=actual_hash,
                type=plan.file_type,
                suffix=plan.suffix,
                export_name=plan.export_name,
                upload_status="uploaded",
                save_status=intake.save_status,
                uploaded_by=user,
            )
            if current is None:
                file_obj = File.objects.create(
                    path=path,
                    role="export",
                    storage_mode="server",
                    project=project,
                    task=task,
                    source=plan.source,
                    **fields,
                )
                outcome = "created"
            else:
                old_staging = get_staging_path(current.storage_key)
                if plan.source is not None:
                    # a re-export from another scene updates its origin; none given
                    # leaves the recorded one alone
                    if _creates_cycle(current, plan.source):
                        raise ValidationError("A file cannot be derived from itself.")
                    current.source = plan.source
                for name, value in fields.items():
                    setattr(current, name, value)
                current.save()
                file_obj = current
                outcome = "updated"
                # the old bytes are superseded; their copy (if any) will skip itself
                transaction.on_commit(lambda: _discard(old_staging))
            _link_export(file_obj, record)
            intake.place(plan)  # last, so a failure rolls the row back
    except IntegrityError:
        intake.discard()
        winner = _active_files_at(project, path).first()
        if winner is None:
            raise
        raise PathConflictError(winner) from None
    except BaseException:
        intake.discard()
        raise

    intake.finish(plan, file_obj)
    return file_obj, outcome


class VerificationFailedError(Exception):
    """The temp file named by a register call is missing or is not the declared bytes."""

    def __init__(self, reason, detail, member=None):
        self.reason = reason  # "missing" | "size" | "hash"
        self.member = member  # the bundle member it was for, if any
        super().__init__(detail)


def verify_tmp_file(tmp_path, size, declared_hash, member=None):
    """
    Check a client-written temp file against what was declared: it is a regular file
    (a symlink is no file of ours), has the declared size, and (unless
    REGISTER_VERIFY_HASH is off) the declared sha256. Raises VerificationFailedError.
    """
    try:
        info = os.lstat(tmp_path)
    except OSError:
        info = None
    if info is None or not stat.S_ISREG(info.st_mode):
        raise VerificationFailedError("missing", f"No temp file at {tmp_path}.", member)
    if info.st_size != size:
        raise VerificationFailedError(
            "size", f"Temp file is {info.st_size} bytes, declared {size}.", member
        )
    if settings.REGISTER_VERIFY_HASH:
        actual = sha256_of(tmp_path)
        if actual != declared_hash:
            raise VerificationFailedError(
                "hash", f"Temp file hash is {actual}, declared {declared_hash}.", member
            )


# "<final filename>.<hex>.tmp": a bare name, never a path
TMP_NAME_PATTERN = re.compile(r"^(?P<final>[^/\\\x00]+)\.(?P<hex>[0-9a-f]+)\.tmp$")


def _make_read_only(path):
    try:
        mode = os.stat(path).st_mode
        os.chmod(path, mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    except OSError:
        logger.warning("Could not make %s read-only", path, exc_info=True)


class _RegisterIntake:
    """Where the bytes come from for a register: a temp file the client already
    wrote next to the final path, moved into place instead of copied."""

    save_status = "copy_successful"

    def __init__(self, tmp_path, dest_path, size, declared_hash):
        self.tmp_path = tmp_path
        self.dest_path = dest_path
        self.size = size
        self.declared_hash = declared_hash

    def stage(self):
        """Check the temp file against what was declared. Nothing is moved yet."""
        verify_tmp_file(self.tmp_path, self.size, self.declared_hash)
        return uuid.uuid4(), self.size, self.declared_hash

    def discard(self):
        _discard(self.tmp_path)

    def place(self, plan):
        os.makedirs(os.path.dirname(self.dest_path), exist_ok=True)  # staging: may be new
        os.replace(self.tmp_path, self.dest_path)

    def finish(self, plan, file_obj):
        _make_read_only(self.dest_path)


def register_file(
    *,
    tmp_name,
    size,
    declared_hash,
    role,
    file_type_name,
    user,
    version=None,
    task=None,
    commit=None,
    source=None,
    export_name=None,
    suffix=None,
):
    """
    Register a file the client wrote straight into the project folder, as a temp
    file named "<final filename>.<hex>.tmp" next to where the file belongs (or in
    SERVER_STORAGE_ROOT/_staging when TRANSFER_TMP_LOCATION is "staging"). Same
    rules, dedup, locks and outcomes as upload_file; only the bytes differ: the temp
    file is verified (size, and sha256 unless REGISTER_VERIFY_HASH is off), then
    os.replace'd onto the final path as the last step inside the locks, the row is
    created or rewritten as uploaded/copy_successful, and the file is made
    read-only (a failure to do so is logged, not raised).

    The temp file is deleted whenever the call does not use it: failed
    verification, dedup, or any error once its location is known. (An error before
    the path is worked out, such as a naming error, has no location to clean.)
    """
    match = TMP_NAME_PATTERN.match(tmp_name) if isinstance(tmp_name, str) else None
    if match is None or match["final"] in (".", ".."):
        raise ValidationError(
            {"tmp_name": ['Must be a bare "<final filename>.<hex>.tmp" name.']}
        )
    if not declared_hash:
        raise ValidationError({"hash": ["This field is required."]})
    try:
        size = int(size)
        if size < 0:
            raise ValueError
    except (TypeError, ValueError):
        raise ValidationError({"size": ["A whole number of bytes is required."]}) from None

    plan = plan_upload(
        filename=match["final"],
        role=role,
        file_type_name=file_type_name,
        version=version,
        task=task,
        commit=commit,
        source=source,
        export_name=export_name,
        suffix=suffix,
    )
    if match["final"] != posixpath.basename(plan.path):
        raise ValidationError(
            {"tmp_name": [f"Must start with the final file name '{posixpath.basename(plan.path)}'."]}
        )
    dest_path = get_production_path(File(project=plan.project, path=plan.path))
    tmp_path = os.path.join(get_transfer_tmp_dir(os.path.dirname(dest_path)), tmp_name)

    intake = _RegisterIntake(tmp_path, dest_path, size, declared_hash)
    try:
        file_obj, outcome = _store(
            plan, declared_hash=declared_hash, user=user, intake=intake
        )
    except BaseException:
        intake.discard()
        raise
    if outcome == "unchanged":
        intake.discard()  # the same bytes are already registered; the temp is spare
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


_TMP_LEFTOVER = re.compile(r"\.[0-9a-f]{32}\.tmp$")


@dataclasses.dataclass
class PruneStagingResult:
    # (path, size) per category: what was deleted (on a dry run, would be)
    blobs: list = dataclasses.field(default_factory=list)  # FILE_STAGING_ROOT
    staged: list = dataclasses.field(default_factory=list)  # SERVER_STORAGE_ROOT/_staging
    tmps: list = dataclasses.field(default_factory=list)  # *.<hex>.tmp under project roots
    errors: list = dataclasses.field(default_factory=list)  # (path, reason)

    @staticmethod
    def total(items):
        return sum(size for _, size in items)


def _old_regular_files(top, cutoff, *, recurse, match=lambda name: True, skip_dirs=()):
    """(path, size) of regular files under `top` last modified before `cutoff` whose
    name passes `match`. Symlinks are never followed or returned."""
    found = []
    if not os.path.isdir(top):
        return found
    for dirpath, dirnames, filenames in os.walk(top, followlinks=False):
        if not recurse:
            dirnames[:] = []
        dirnames[:] = [d for d in dirnames if os.path.join(dirpath, d) not in skip_dirs]
        for name in filenames:
            if not match(name):
                continue
            path = os.path.join(dirpath, name)
            try:
                info = os.lstat(path)
            except OSError:
                continue
            if stat.S_ISREG(info.st_mode) and info.st_mtime < cutoff:
                found.append((path, info.st_size))
    return found


def prune_staging(hours=24, *, dry_run=False):
    """
    Delete leftovers of transfers that never finished, older than `hours`:
      a) blobs in FILE_STAGING_ROOT (uuid-named), except the storage_key of an active
         File row still save_status "pending" (its copy has yet to run);
      b) everything in SERVER_STORAGE_ROOT/_staging;
      c) "*.<32 hex>.tmp" files under the project roots.
    Nothing else is touched.
    """
    from files.storage import STAGING_DIR_NAME
    from productions.models import Project

    cutoff = time.time() - hours * 3600
    result = PruneStagingResult()

    pending = {
        str(key)
        for key in File.objects.filter(
            save_status="pending", deleted_at__isnull=True
        ).values_list("storage_key", flat=True)
    }

    def is_blob(name):
        try:
            return str(uuid.UUID(name)) == name and name not in pending
        except ValueError:
            return False

    result.blobs = _old_regular_files(
        settings.FILE_STAGING_ROOT, cutoff, recurse=True, match=is_blob
    )
    root = settings.SERVER_STORAGE_ROOT
    staging_dir = os.path.join(root, STAGING_DIR_NAME)
    result.staged = _old_regular_files(staging_dir, cutoff, recurse=False)

    seen = set()
    for root_dir in Project.objects.exclude(root_dir="").values_list("root_dir", flat=True):
        try:
            top = get_production_path(File(project=Project(root_dir=root_dir), path="x"))
        except ProductionPathError:
            continue
        top = os.path.dirname(top)  # the project folder
        if top in seen:
            continue
        seen.add(top)
        for entry in _old_regular_files(
            top, cutoff, recurse=True, match=lambda n: _TMP_LEFTOVER.search(n) is not None,
            skip_dirs=(staging_dir,),
        ):
            if entry[0] not in {p for p, _ in result.tmps}:  # nested project roots overlap
                result.tmps.append(entry)

    if not dry_run:
        for category in (result.blobs, result.staged, result.tmps):
            for path, size in list(category):
                try:
                    os.remove(path)
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    result.errors.append((path, str(exc)))
                    category.remove((path, size))
    return result
