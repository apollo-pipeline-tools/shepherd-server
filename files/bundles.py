"""
Bundles: an export that is a folder of files, registered (not uploaded) from temp
files the client wrote into the bundle folder. See register_bundle.
"""

import hashlib
import logging
import os
import posixpath
import re
import stat
import uuid

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.fields import WINDOWS_RESERVED
from files.models import File, FileType
from files.services import (
    PathConflictError,
    VerificationFailedError,
    _creates_cycle,
    _discard,
    _link_export,
    _make_read_only,
    plan_upload,
    verify_tmp_file,
)
from files.storage import (
    HashMismatchError,
    copy_to_temp,
    get_production_path,
    get_staging_path,
    get_transfer_tmp_dir,
)
from tasks.models import Task

logger = logging.getLogger(__name__)

MEMBER_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
# "<member>.<hex>.tmp"
TMP_SUFFIX_PATTERN = re.compile(r"^\.[0-9a-f]+\.tmp$")


class ApplyFailedError(Exception):
    """Moving the members into place failed midway; `file` records what is on disk."""

    def __init__(self, file_obj, detail):
        self.file = file_obj
        super().__init__(detail)


def bundle_hash(manifest):
    """sha256 of the members' "name:hash\\n" lines, sorted by name."""
    lines = "".join(f"{m['name']}:{m['hash']}\n" for m in sorted(manifest, key=lambda m: m["name"]))
    return hashlib.sha256(lines.encode()).hexdigest()


def _bad(field, message):
    return ValidationError({field: [message]})


def clean_member_name(name):
    """A member's file name: lowercase, path-safe, never a Windows-reserved or .tmp name."""
    if not isinstance(name, str):
        raise _bad("manifest", "Member names must be strings.")
    name = name.strip().lower()
    if (
        not MEMBER_PATTERN.match(name)
        or name.endswith(".")  # Windows drops trailing dots, so 'a.' would be 'a'
        or name.endswith(".tmp")
        or name.split(".")[0] in WINDOWS_RESERVED
    ):
        raise _bad("manifest", f"Invalid member name '{name}'.")
    return name


def parse_manifest(manifest):
    """The manifest as a list of {name, size, hash} (names cleaned, unique), by name."""
    if not isinstance(manifest, list) or not manifest:
        raise _bad("manifest", "A non-empty list of {name, size, hash} is required.")
    members = {}
    for entry in manifest:
        if not isinstance(entry, dict):
            raise _bad("manifest", "Each member must be {name, size, hash}.")
        name = clean_member_name(entry.get("name"))
        size, digest = entry.get("size"), entry.get("hash")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            raise _bad("manifest", f"Member '{name}' needs a whole number size.")
        digest = digest.lower() if isinstance(digest, str) else digest
        if not isinstance(digest, str) or not SHA256_PATTERN.match(digest):
            raise _bad("manifest", f"Member '{name}' needs a sha256 hash (64 hex digits).")
        if name in members:
            raise _bad("manifest", f"Duplicate member '{name}'.")
        members[name] = {"name": name, "size": size, "hash": digest}
    return [members[n] for n in sorted(members)]


def parse_tmp_names(tmp_names, members):
    """{member: tmp_name}: keys are manifest members, values "<member>.<hex>.tmp"."""
    if tmp_names is None:
        tmp_names = {}
    if not isinstance(tmp_names, dict):
        raise _bad("tmp_names", "Must be an object of {member_name: tmp_name}.")
    names = {m["name"] for m in members}
    result = {}
    for member, tmp_name in tmp_names.items():
        key = member.strip().lower() if isinstance(member, str) else member
        if key not in names or key in result:
            raise _bad("tmp_names", f"'{member}' is not a member of the manifest.")
        if (
            not isinstance(tmp_name, str)
            or not tmp_name.startswith(key)
            or not TMP_SUFFIX_PATTERN.match(tmp_name[len(key):])
        ):
            raise _bad("tmp_names", f'Must be "{key}.<hex>.tmp", a bare name.')
        result[key] = tmp_name
    return result


def parse_staging_keys(staging_keys, members):
    """{member: staging_key}: keys are manifest members, values uuids of blobs
    uploaded to POST /files/staging/."""
    if not isinstance(staging_keys, dict):
        raise _bad("staging_keys", "Must be an object of {member_name: staging_key}.")
    names = {m["name"] for m in members}
    result = {}
    for member, key in staging_keys.items():
        name = member.strip().lower() if isinstance(member, str) else member
        if name not in names or name in result:
            raise _bad("staging_keys", f"'{member}' is not a member of the manifest.")
        try:
            result[name] = str(uuid.UUID(str(key)))
        except ValueError:
            raise _bad("staging_keys", f"'{key}' is not a staging key.") from None
    return result


def _on_disk(path, size):
    """True if `path` is a regular file of `size` bytes."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size == size


def register_bundle(
    *,
    manifest,
    role,
    file_type_name,
    user,
    version=None,
    task=None,
    commit=None,
    source=None,
    export_name=None,
    tmp_names=None,
    staging_keys=None,
):
    """
    Register a folder of files as one export. The client sends the full manifest of
    what the folder should hold, and each new or changed member either as a temp file
    it wrote itself, "<member>.<hex>.tmp" (`tmp_names`, direct transfer), or as a blob
    it uploaded to POST /files/staging/ (`staging_keys`, for remote users). Exactly
    one of the two is given. Blobs are copied to a unique temp file in the bundle
    folder (hash-checked) before the lock is taken, then applied like any temp file,
    and are deleted once the apply succeeded (kept after a failure, so a retry
    needn't upload again; prune_staging clears them in the end).

    Returns (file, outcome): "created", "updated" or "unchanged" (the manifest
    is the current one and every member is on disk with its size; otherwise any
    member that is missing or the wrong size needs a temp file). There is one active
    export per (task, export_name) across kinds, so a bundle and a single-file export
    by one name conflict either way (PathConflictError).

    Every member must be unchanged (same name, size and hash as the current manifest,
    and on disk with that size) or have a temp file that passes size and hash
    (REGISTER_VERIFY_HASH). Any failure raises VerificationFailedError(member=...)
    and nothing on disk changes. Otherwise, under the task lock, the temp files are
    os.replace'd, members of the OLD manifest that are not in the new one are
    removed (nothing else in the folder is ever touched), and the row is rewritten.
    If a move or removal fails midway the row records what is actually on disk with
    save_status copy_failed and ApplyFailedError is raised.

    Every temp file given is gone afterwards, whatever the outcome (once its folder
    is known; a malformed name is never touched).
    """
    if role != "export":
        raise _bad("kind", "Only exports can be bundles.")
    if (tmp_names is None) == (staging_keys is None):
        raise _bad("tmp_names", "Give exactly one of tmp_names and staging_keys.")
    members = parse_manifest(manifest)
    tmp_by_member = parse_tmp_names(tmp_names, members) if staging_keys is None else {}
    blobs = (
        {m: get_staging_path(k) for m, k in parse_staging_keys(staging_keys, members).items()}
        if staging_keys is not None
        else {}
    )

    file_type = FileType.objects.filter(name=file_type_name, deleted_at__isnull=True).first()
    if not file_type:
        raise ValidationError(f"Unknown file type: {file_type_name}")
    if not file_type.extensions:
        raise ValidationError(f"File type '{file_type.name}' has no extensions.")
    # the naming rules need an extension to resolve the export folder; the folder
    # does not depend on it
    plan = plan_upload(
        filename=f"bundle.{file_type.extensions[0]}",
        role="export",
        file_type_name=file_type_name,
        version=version,
        task=task,
        commit=commit,
        source=source,
        export_name=export_name,
    )
    folder = plan.path_info["directory"]
    dest_dir = get_production_path(File(project=plan.project, path=folder))
    tmp_dir = get_transfer_tmp_dir(dest_dir)
    tmp_paths = {m: os.path.join(tmp_dir, t) for m, t in tmp_by_member.items()}

    try:
        for member in members:
            ext = member["name"].rsplit(".", 1)[-1] if "." in member["name"] else ""
            if ext not in file_type.extensions:
                raise _bad(
                    "manifest",
                    f"Member '{member['name']}': unsupported extension '{ext}' "
                    f"for file type '{file_type.name}'.",
                )
        result = _register(
            plan, members, tmp_paths, dest_dir=dest_dir, folder=folder,
            file_type=file_type, user=user, blobs=blobs,
        )
        for blob in blobs.values():
            _discard(blob)  # applied (or already in place): the blobs are spent
        return result
    finally:
        for path in tmp_paths.values():
            _discard(path)  # gone already when it was moved into place


def _register(plan, members, tmp_paths, *, dest_dir, folder, file_type, user, blobs):
    project, task = plan.project, plan.task
    new_hash = bundle_hash(members)
    verified = set()

    def current_bundle():
        """The active bundle for this export_name, or None. A single-file export
        by this name (or something else at the folder path) is a conflict."""
        same_name = File.objects.filter(
            task=task, role="export", export_name=plan.export_name, deleted_at__isnull=True
        )
        for other in same_name:
            if other.kind != "bundle":
                raise PathConflictError(other)
        other = File.objects.filter(
            project=project, path=folder, deleted_at__isnull=True
        ).first()
        if other is not None and not (other.kind == "bundle" and other.task_id == task.pk):
            raise PathConflictError(other)
        return other

    def unchanged_members(current):
        old = {m["name"]: m for m in (current.manifest if current else [])}
        return {
            m["name"]
            for m in members
            if old.get(m["name"]) == m and _on_disk(os.path.join(dest_dir, m["name"]), m["size"])
        }

    def all_in_place(current):
        """Same manifest as the current one AND every member really on disk."""
        return (
            current is not None
            and current.hash == new_hash
            and len(unchanged_members(current)) == len(members)
        )

    def missing_reason(current, member):
        """Why a member with no temp file can't be taken as it is: its file is not
        there ("missing"), or the manifest says it should be but it has another size."""
        old = {m["name"]: m for m in (current.manifest if current else [])}
        path = os.path.join(dest_dir, member["name"])
        if old.get(member["name"]) == member and os.path.lexists(path):
            return "size"
        return "missing"

    def copy_blob(member):
        """Copy a member's staged blob to a unique temp file in the bundle folder
        (it may sit on another filesystem), checking size first and the hash as it
        is copied. The temp file is then as good as a verified client-written one."""
        name = member["name"]
        blob = blobs[name]
        try:
            info = os.lstat(blob)
        except OSError:
            info = None
        if info is None or not stat.S_ISREG(info.st_mode):
            raise VerificationFailedError(
                "missing", f"No staged blob for member '{name}'.", name
            )
        if info.st_size != member["size"]:
            raise VerificationFailedError(
                "size", f"Staged blob for '{name}' is {info.st_size} bytes, declared {member['size']}.", name
            )
        try:
            tmp_paths[name] = copy_to_temp(blob, os.path.join(dest_dir, name), member["hash"])
        except HashMismatchError:
            raise VerificationFailedError(
                "hash", f"Staged blob for '{name}' does not have the declared hash.", name
            ) from None
        verified.add(name)

    def verify_needed(current):
        """Verify the temp file of every member that is not already in place."""
        skip = unchanged_members(current)
        for m in members:
            if m["name"] in skip or m["name"] in verified:
                continue
            if m["name"] in blobs and m["name"] not in tmp_paths:
                copy_blob(m)
                continue
            tmp = tmp_paths.get(m["name"])
            if tmp is None:
                reason = missing_reason(current, m)
                raise VerificationFailedError(
                    reason,
                    f"Member '{m['name']}' is "
                    + ("not the declared size on disk" if reason == "size" else "not on disk")
                    + " and no temp file was given for it.",
                    m["name"],
                )
            verify_tmp_file(tmp, m["size"], m["hash"], member=m["name"])
            verified.add(m["name"])
        return skip

    # an unlocked first pass: hash the temp files before taking the lock, so a big
    # bundle does not hold up the task's other exports
    current_now = current_bundle()
    if not all_in_place(current_now):
        verify_needed(current_now)

    failure = None
    try:
        with transaction.atomic():
            Task.objects.select_for_update().get(pk=task.pk)
            current = current_bundle()
            if all_in_place(current):
                _link_export(current, plan.record)
                return current, "unchanged"
            skip = verify_needed(current)  # re-checked: current may have moved on

            old = {m["name"]: m for m in (current.manifest if current else [])}
            disk = dict(old)  # what the folder holds, tracked as we go
            os.makedirs(dest_dir, exist_ok=True)
            try:
                for m in members:
                    if m["name"] in skip:
                        continue
                    final = os.path.join(dest_dir, m["name"])
                    os.replace(tmp_paths[m["name"]], final)
                    disk[m["name"]] = m
                    _make_read_only(final)
                new_names = {m["name"] for m in members}
                for name in sorted(set(old) - new_names):  # old members only
                    try:
                        os.remove(os.path.join(dest_dir, name))
                    except FileNotFoundError:
                        pass
                    disk.pop(name, None)
            except OSError as exc:
                logger.exception("Applying bundle %s failed", folder)
                failure = str(exc)

            manifest = sorted(disk.values(), key=lambda m: m["name"])
            if failure is not None and current is None and not manifest:
                raise ApplyFailedError(None, failure)  # nothing on disk to record
            fields = dict(
                name=posixpath.basename(folder),
                size=sum(m["size"] for m in manifest),
                hash=bundle_hash(manifest),
                manifest=manifest,
                type=file_type,
                export_name=plan.export_name,
                upload_status="uploaded",
                save_status="copy_failed" if failure else "copy_successful",
                uploaded_by=user,
            )
            if current is None:
                file_obj = File.objects.create(
                    path=folder, role="export", kind="bundle", storage_mode="server",
                    project=project, task=task, source=plan.source, **fields,
                )
                outcome = "created"
            else:
                if plan.source is not None:
                    if _creates_cycle(current, plan.source):
                        raise ValidationError("A file cannot be derived from itself.")
                    current.source = plan.source
                for name, value in fields.items():
                    setattr(current, name, value)
                current.save()
                file_obj, outcome = current, "updated"
            _link_export(file_obj, plan.record)
    except IntegrityError:
        winner = File.objects.filter(project=project, path=folder, deleted_at__isnull=True).first()
        if winner is None:
            raise
        raise PathConflictError(winner) from None

    if failure is not None:
        raise ApplyFailedError(file_obj, failure)
    return file_obj, outcome
