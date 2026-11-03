from celery import shared_task
from django.db import transaction

from files.storage import (
    ProductionPathError,
    copy_into_place,
    get_copy_source,
    get_production_path,
    load_for_copy,
    record_copy_status,
)


@shared_task(bind=True, max_retries=5, default_retry_delay=30)
def copy_to_production(self, file_id, expected_hash=None):
    """
    expected_hash is the content the copy was queued for; if the row has moved on
    (or was deleted) the copy is superseded and skipped. None means "whatever the
    row holds now" (manual calls).
    """
    from files.models import File

    if expected_hash is None:
        expected_hash = File.objects.filter(id=file_id).values_list("hash", flat=True).first()
        if expected_hash is None:
            return

    try:
        # row locked while the bytes are written: see run_copy_inline
        with transaction.atomic():
            file_obj = load_for_copy(file_id, expected_hash, lock=True)
            if file_obj is None:
                return
            if file_obj.save_status == "copy_successful":
                return  # duplicate trigger is a no-op, not an error
            dest = get_production_path(file_obj)
            copy_into_place(get_copy_source(file_obj, dest), dest, expected_hash)
            record_copy_status(file_id, expected_hash, "copy_successful")
    except ProductionPathError:
        record_copy_status(file_id, expected_hash, "copy_failed")  # no retry can fix this
        return
    except (IOError, OSError) as exc:
        try:
            raise self.retry(exc=exc)
        except (self.MaxRetriesExceededError, IOError, OSError):
            record_copy_status(file_id, expected_hash, "copy_failed")
            # notify_copy_failed(file_obj)

        return

    # notify_copy_succeeded(file_obj)
