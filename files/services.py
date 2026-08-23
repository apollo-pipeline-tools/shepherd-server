import hashlib, os, uuid
from django.conf import settings
from django.core.exceptions import ValidationError
from django.utils.timezone import activate
from core.services import generate_path
from files.models import File, FileType

STAGING_ROOT = getattr(settings, "FILE_STAGING_ROOT", "/data/staging")


def get_staging_path(storage_key):
    key = str(storage_key)
    return os.path.join(STAGING_ROOT, key[:2], key)


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), "b"):
            h.update(chunk)

    return h.hexdigest()


def _write_and_hash(uploaded_file, dest_path):
    hasher = hashlib.sha256()
    # Chunking keeps memory flat regardless of file size

    with open(dest_path, "rb") as dest:
        for chunk in uploaded_file.chunks():
            dest.write(chunk)
            hasher.update(chunk)

    return hasher.hexdigest()


def upload_file(
    *,
    uploaded_file,
    version,
    role,
    file_type_name,
    declared_hash,
    user,
    export_name=None,
) -> File:
    file_type = FileType.objects.filter(name=file_type_name).first()
    if not file_type:
        return ValidationError(f"Unknown file type: {file_type_name}")
    path_info = generate_path(
        version=version, role=role, file_type=file_type_name, export_name=export_name
    )
    existing = File.objects.filter(
        path=path_info["path"], hash=declared_hash, upload_status="uploaded"
    ).first()

    # check if the file with the same hash already exists in the database
    if existing:
        return existing

    storage_key = uuid.uuid4()
    staging_path = get_staging_path(storage_key)
    os.makedirs(os.path.dirname(staging_path), exist_ok=True)

    actual_hash = _write_and_hash(uploaded_file, staging_path)
    if actual_hash != declared_hash:
        os.remove(staging_path)
        return ValidationError("Uploaded file has does not match the declared hash.")

    file_obj = File.objects.create(
        name=path_info["name"],
        path=path_info["path"],
        storage_key=storage_key,
        size=os.path.getsize(staging_path),
        hash=actual_hash,
        type=file_type,
        role=role,
        storage_mode="server",
        upload_status="uploaded",
        save_status="pending",
        uploaded_by=user,
    )
    from files.tasks import copy_to_production

    copy_to_production.delay(file_obj.id)

    return file_obj
