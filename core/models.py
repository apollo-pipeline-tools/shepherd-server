from django.db import models
from django.utils import timezone
import uuid


class ActiveModelQuerySet(models.QuerySet):
    """
    Filter soft-deleted records out of standard queries.
    """

    def active(self):
        return self.filter(deleted_at__isnull=True)

    def not_active(self):
        return self.filter(deleted_at__isnull=False)


class BaseModel(models.Model):
    """
    Abstract base class providing UUID primary keys, standard timestamps, 
    and soft deletion functionality to all Apollo models.
    """
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    modified_at = models.DateTimeField(auto_now=True, null=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = ActiveModelQuerySet.as_manager()

    class Meta:
        abstract = True

    @property
    def is_active(self):
        """Returns True if the record has not been soft-deleted."""
        return self.deleted_at is None

    def soft_delete(self):
        """
        Soft deletes the record by setting deleted_at to the current time.
        We pass update_fields to prevent overwriting other concurrent saves.
        """
        self.deleted_at = timezone.now()
        self.save(update_fields=['deleted_at'])
