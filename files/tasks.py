from celery import shared_task

from files.storage import ProductionPathError, perform_copy, record_copy_status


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
        perform_copy(file_id, expected_hash)
    except ProductionPathError:
        record_copy_status(file_id, expected_hash, "copy_failed")  # no retry can fix this
    except (IOError, OSError) as exc:
        try:
            raise self.retry(exc=exc)
        except (self.MaxRetriesExceededError, IOError, OSError):
            record_copy_status(file_id, expected_hash, "copy_failed")
            # notify_copy_failed(file_id)
    # notify_copy_succeeded(file_id)
