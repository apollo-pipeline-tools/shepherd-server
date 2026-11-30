import uuid

from django.contrib.postgres.fields import ArrayField
from django.core.exceptions import ValidationError
from django.db import models
from core.capabilities import CAPABILITIES
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from core.models import BaseModel
from users.managers import CustomUserManager


class Department(BaseModel):
    name = models.TextField()
    short_name = models.TextField()
    color = models.CharField(max_length=7)
    metadata = models.JSONField(default=dict, blank=True)

    def __str__(self):
        return self.name


class Role(BaseModel):

    name = models.CharField(max_length=100, unique=True)
    is_supervisor = models.BooleanField(
        default=False,
        help_text="Can review/approve work and manage task assignments across artists.",
    )
    is_admin = models.BooleanField(
        default=False,
        help_text="Can manage user accounts and studio-wide configuration.",
    )
    is_client = models.BooleanField(
        default=False,
        help_text="Has very limited access. Can only view certain comments, tasks, previews and files.",
    )

    capabilities = ArrayField(
        models.CharField(max_length=50),
        default=list,
        blank=True,
        help_text="Extra abilities on top of the role flags (see core/capabilities.py).",
    )

    def clean(self):
        super().clean()
        unknown = [c for c in self.capabilities or [] if c not in CAPABILITIES]
        if unknown:
            raise ValidationError(
                {"capabilities": f"Unknown capability: {', '.join(map(str, unknown))}"}
            )

    def __str__(self):
        return self.name


class User(AbstractBaseUser, PermissionsMixin, BaseModel):
    username = models.CharField(max_length=150, unique=True)
    first_name = models.CharField(max_length=150, blank=True)
    last_name = models.CharField(max_length=150, blank=True)
    email = models.EmailField(unique=True)

    role = models.ForeignKey(
        Role, on_delete=models.SET_NULL, null=True, related_name="users"
    )
    departments = models.ManyToManyField(Department, related_name="users", blank=True)

    avatar = models.FileField(upload_to="avatars/", null=True, blank=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    last_seen = models.DateTimeField(null=True, blank=True)
    email_verified = models.BooleanField(default=False)

    # Where the user works from: "studio" machines can reach the production share
    # directly; "remote" ones transfer over HTTP. Admin-only to change.
    SITES = [("studio", "Studio"), ("remote", "Remote")]
    site = models.CharField(max_length=10, choices=SITES, default="studio")

    # will be wired up later when we build the FilterPreset model. TODO
    # filter_presets = models.ManyToManyField('FilterPreset', blank=True)

    # Django requires this to be the unique identifier for the model
    USERNAME_FIELD = "username"
    # Prompts for email when creating superusers via CLI
    REQUIRED_FIELDS = ["email"]

    objects = CustomUserManager()

    def __str__(self):
        return self.email

    def get_full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    @property
    def is_admin(self):
        return bool(self.role and self.role.is_admin)

    @property
    def is_supervisor(self):
        # admin implies supervisor -- an admin can do everything a
        # supervisor can, without a studio having to check both boxes
        return bool(self.role and (self.role.is_supervisor or self.role.is_admin))

    @property
    def is_client(self):
        return bool(self.role and self.role.is_client)

    def deactivate(self):
        """Distinct from soft_delete; deactivates login ability."""
        self.is_active = False
        self.save(update_fields=["is_active"])


class JWTToken(BaseModel):
    """
    Tracks active refresh tokens to allow per-device revocation
    and session auditing.
    """

    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="active_tokens"
    )
    os = models.CharField(max_length=50, blank=True)
    browser = models.CharField(max_length=150, blank=True)
    ip = models.GenericIPAddressField(null=True, blank=True)

    # The actual refresh token value
    refresh_token = models.TextField(unique=True)
    is_active = models.BooleanField(default=True)
    expires_time = models.DateTimeField()

    def __str__(self):
        return f"Token for {self.user.username} ({self.ip})"


class HandoffCode(models.Model):
    """
    One-time code a logged-in client hands to a DCC it launches, which the DCC
    exchanges for its own token pair. Only the SHA-256 of the code is stored.
    Hard-deleted, so not a BaseModel.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    code_hash = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(
        User, on_delete=models.CASCADE, related_name="handoff_codes"
    )
    client = models.CharField(max_length=32)  # e.g. "maya"
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    used_at = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"Handoff code for {self.client}"
