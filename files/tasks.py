import os, shutil, hashlib
from celery import shared_task
from files.models import File
from utils.naming import get_staging_path


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


@shared_task(bind=True, max_retries=5, default_retry_delay=30)
def copy_to_production(self, file_id):
    try:
        file_obj = File.objects.get(id=file_id)
    except File.DoesNotExist:
        return

    if file_obj.save_status == "copy_successful":
        return  # duplicate trigger is a no-op, not an error

    staging_path = get_staging_path(file_obj.storage_key)
    production_path = file_obj.path
    tmp_path = production_path + ".tmp"

    try:
        shutil.copy2(staging_path, tmp_path)
        if _sha256(tmp_path) != file_obj.hash:
            raise IOError("Copied file hash mismatch -- corrupt copy.")
        os.rename(tmp_path, production_path)  # atomic on the same filesystem
    except (IOError, OSError) as exc:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        try:
            raise self.retry(exc=exc)
        except (self.MaxRetriesExceededError, IOError, OSError):
            file_obj.save_status = "copy_failed"
            file_obj.save(update_fields=["save_status"])
            # notify_copy_failed(file_obj)

        return

    file_obj.save_status = "copy_successful"
    file_obj.save(update_fields=["save_status"])
    # notify_copy_succeeded(file_obj)
