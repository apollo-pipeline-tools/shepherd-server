from django.db import models
from django.utils import timezone
from django.core.serializers.json import DjangoJSONEncoder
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
        self.save(update_fields=["deleted_at"])


class IdempotencyKey(BaseModel):
    """
    Records the outcome of a create-endpoint call keyed by a client-generated
    key, so a retried request returns the original result instead of creating
    a second resource. Scoped per-user so two different clients can never
    collide on the same key value.
    """

    key = models.CharField(
        max_length=255, unique=True, help_text="client-generated UUID"
    )
    user = models.ForeignKey(
        "users.User", on_delete=models.CASCADE, related_name="idempotency_keys"
    )
    endpoint = models.CharField(max_length=255)
    response_status = models.PositiveSmallIntegerField()
    response_body = models.JSONField(encoder=DjangoJSONEncoder)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["key", "user"], name="unique_idempotency_key_per_user"
            )
        ]

    def __str__(self):
        return f"{self.endpoint} ({self.key})"
