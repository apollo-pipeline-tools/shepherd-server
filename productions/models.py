from django.db import models

from core.models import BaseModel
from users.models import User


class Project(BaseModel):
    name = models.TextField()
    code = models.CharField(max_length=50, unique=True)

    PRODUCTION_TYPES = [
        ("film", "Film"),
        ("tv", "TV"),
        ("commercial", "Commercial"),
        ("game", "Game"),
        ("other", "Other"),
    ]
    STATUS_CHOICES = [
        ("planning", "Planning"),
        ("active", "Active"),
        ("on_hold", "On Hold"),
        ("completed", "Completed"),
        ("cancelled", "Cancelled"),
    ]
    production_type = models.CharField(max_length=20, choices=PRODUCTION_TYPES)
    production_style = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES)

    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)

    root_dir = models.CharField(max_length=500)
    render_dir = models.CharField(max_length=500, blank=True)

    team = models.ManyToManyField(User, related_name="projects", blank=True)
    clients = models.ManyToManyField(User, related_name="client_projects", blank=True)

    task_types = models.ManyToManyField(
        "tasks.TaskType", related_name="projects", blank=True
    )
    task_statuses = models.ManyToManyField(
        "tasks.TaskStatus", related_name="projects", blank=True
    )

    STORAGE_MODES = [
        ("local", "Local"),
        ("server", "Server"),
        ("cloud", "Cloud"),
        ("auto", "Auto"),
    ]
    storage_mode = models.CharField(
        max_length=20, choices=STORAGE_MODES, default="local"
    )

    metadata = models.JSONField(default=dict, blank=True)
    avatar = models.CharField(max_length=500, blank=True)

    def __str__(self):
        return f"{self.name} {self.code}"


class AssetType(BaseModel):
    name = models.TextField()
    short_name = models.TextField()
    icon = models.ImageField(upload_to="asset_types/", null=True, blank=True)

    def __str__(self):
        return self.name


class Entity(BaseModel):
    name = models.TextField()
    parent = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="children",
    )
    project = models.ForeignKey(
        "Project", on_delete=models.CASCADE, related_name="%(class)s"
    )
    description = models.TextField(blank=True)
    thumbnail = models.ImageField(upload_to="thumbnails/", null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        abstract = True


class CutUnit(Entity):
    """
    Represents structural units in film/TV production (Episode, Sequence, Shot).
    Self-referential parent FK defines hierarchy (Shot -> Sequence -> Episode).
    """

    TYPE_CHOICES = [
        ("episode", "Episode"),
        ("sequence", "Sequence"),
        ("shot", "Shot"),
    ]
    type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    location = models.TextField(blank=True)
    start_frame = models.IntegerField(default=0)
    end_frame = models.IntegerField(default=1)

    @property
    def duration(self):
        """Calculate the unit duration"""
        if self.start_frame is not None and self.end_frame is not None:
            return self.end_frame - self.start_frame + 1
        return 0

    @property
    def category(self):
        """Token mapping for Naming Service."""
        return {
            "episode": "ep",
            "sequence": "seq",
            "shot": "cut",
        }.get(self.type, "cut")

    @property
    def epiosde(self):
        """Recursively resolves parent episode name for naming tokens."""
        if self.type == "episode":
            return self.name
        if self.type == "sequence":
            return self.parent.name if self.parent else ""
        if self.type == "shot":
            if self.parent and self.parent.parent:
                return self.parent.parent.name
            elif self.parent:
                return self.parent.name
        return ""

    @property
    def sequence(self):
        """Resolves sequence name for naming tokens."""
        if self.type == "sequence":
            return self.name
        if self.type == "shot":
            return self.parent.name if self.parent else ""
        return ""

    def __str__(self):
        return f"{self.project.code} | {self.type.title()}: {self.name}"


class Asset(Entity):
    """
    Represents a named production asset (e.g., 'Potato').
    """

    type = models.ForeignKey(AssetType, on_delete=models.PROTECT, related_name="assets")
    sequence = models.IntegerField(
        default=0,
        help_text="Sequence integer disambiguates assets sharing the same base name.",
    )

    @property
    def category(self):
        """Token mapping for Naming Service (always 'lib')."""
        return "lib"

    def save(self, *args, **kwargs):
        """Auto-increments sequence number for same-named assets in projects"""
        if self._state.adding and self.sequence == 0:
            existing_count = Asset.objects.filter(
                project=self.project, name__iexact=self.name
            ).count()
            self.sequence = existing_count
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name}_{self.sequence:02d} | {self.type}"


class Variation(BaseModel):
    """
    The actual unit of work within an Asset (e.g., 'hero', 'damaged').
    Tasks attach to Variations, not directly to Assets.
    """

    head = models.ForeignKey(Asset, on_delete=models.CASCADE, related_name="variations")
    number = models.PositiveIntegerField(default=1)
    name = models.CharField(max_length=100, default="main")
    thumbnail = models.ImageField(upload_to="variations/", null=True, blank=True)

    # Track which CutUnits use this specific variation
    cuts = models.ManyToManyField(CutUnit, related_name="variations", blank=True)

    @property
    def variation(self):
        """Zero-padded variation code for Naming Service (e.g., 'var001')."""
        return f"var{self.number:03d}"

    @property
    def project(self):
        """Owning project, through the asset head -- lets Task.project work for asset tasks."""
        return self.head.project if self.head else None

    @property
    def short_asset_type(self):
        """Exposes asset type short code to Naming Service via asset relation."""
        return self.head.type.short_name if self.head and self.head.type else ""

    def save(self, *args, **kwargs):
        """Auto-increments variation number per asset on creation."""
        if self._state.adding and self.number == 1:
            last_var = (
                Variation.objects.filter(head=self.head).order_by("-number").first()
            )
            if last_var:
                self.number = last_var.number + 1
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.head.name} - {self.name} ({self.variation})"
