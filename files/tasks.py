from celery import shared_task

from files.models import File
from files.storage import (
    ProductionPathError,
    copy_into_place,
    get_copy_source,
    get_production_path,
)


@shared_task(bind=True, max_retries=5, default_retry_delay=30)
def copy_to_production(self, file_id):
    try:
        file_obj = File.objects.select_related("project", "source__project").get(id=file_id)
    except File.DoesNotExist:
        return

    if file_obj.save_status == "copy_successful":
        return  # duplicate trigger is a no-op, not an error

    try:
        dest = get_production_path(file_obj)
        copy_into_place(get_copy_source(file_obj, dest), dest, file_obj.hash)
    except ProductionPathError:
        file_obj.save_status = "copy_failed"  # nothing a retry could fix
        file_obj.save(update_fields=["save_status"])
        return
    except (IOError, OSError) as exc:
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
