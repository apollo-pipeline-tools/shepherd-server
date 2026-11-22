from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import Max

from core.fields import NameField, validate_relative_dir
from core.models import BaseModel
from users.models import User


def store_wip_default():
    """A callable, so migrations record the function rather than the setting's value."""
    return settings.STORE_WIP_DEFAULT


class Project(BaseModel):
    name = models.TextField()
    code = NameField(max_length=50, unique=True)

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

    # Folder of this project under settings.SERVER_STORAGE_ROOT (and the client
    # storage roots); relative, e.g. "prj" or "film/prj". Blank defaults to the code.
    root_dir = models.CharField(
        max_length=500, blank=True, validators=[validate_relative_dir]
    )
    # whether commit (WIP) files are stored on the server for this project
    store_wip = models.BooleanField(default=store_wip_default)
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

    def save(self, *args, **kwargs):
        # root_dir is lowercase like the code; blank means a folder named after the project
        self.root_dir = (self.root_dir or "").strip().lower() or (self.code or "").strip().lower()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} {self.code}"


class AssetType(BaseModel):
    name = models.TextField()
    short_name = NameField()
    icon = models.ImageField(upload_to="asset_types/", null=True, blank=True)

    def __str__(self):
        return self.name


class Entity(BaseModel):
    name = NameField()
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


ALLOWED_PARENT_TYPES = {
    "episode": (None,),
    "sequence": (None, "episode"),
    "shot": (None, "episode", "sequence"),
}


def cutunit_hierarchy_errors(type, parent, project_id):
    """{field: message} for an invalid episode/sequence/shot placement; {} if fine.

    Shared by CutUnit.clean() and CutUnitSerializer.validate().
    """
    errors = {}
    if parent is None:
        return errors
    allowed = ALLOWED_PARENT_TYPES.get(type)
    if allowed is not None and parent.type not in allowed:
        errors["parent"] = {
            "episode": "An episode cannot have a parent.",
            "sequence": "A sequence's parent must be an episode (or none).",
            "shot": "A shot's parent must be an episode or a sequence (or none).",
        }[type]
    elif project_id is not None and parent.project_id != project_id:
        errors["parent"] = "Parent must belong to the same project."
    return errors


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

    def clean(self):
        super().clean()
        errors = cutunit_hierarchy_errors(self.type, self.parent, self.project_id)
        if errors:
            raise ValidationError(errors)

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
    def episode(self):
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


def asset_parent_errors(parent, project_id, pk=None):
    """{field: message} for an asset parent in another project or the asset itself; {} if fine."""
    if parent is None:
        return {}
    if pk is not None and parent.pk == pk:
        return {"parent": "An asset cannot be its own parent."}
    if project_id is not None and parent.project_id != project_id:
        return {"parent": "Parent must belong to the same project."}
    return {}


class Asset(Entity):
    """
    Represents a named production asset (e.g., 'Potato').
    """

    type = models.ForeignKey(AssetType, on_delete=models.PROTECT, related_name="assets")
    sequence = models.IntegerField(
        default=0,
        help_text="1-based; disambiguates assets sharing a name in a project. Assigned on create.",
    )

    def clean(self):
        super().clean()
        errors = asset_parent_errors(self.parent, self.project_id, self.pk)
        if errors:
            raise ValidationError(errors)

    @property
    def category(self):
        """Token mapping for Naming Service (always 'lib')."""
        return "lib"

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["project", "name", "sequence"],
                name="unique_asset_project_name_sequence",
            )
        ]

    def save(self, *args, **kwargs):
        """
        On create, assign sequence = 1 + highest sequence among same-named assets
        in the project, soft-deleted ones included so numbers are never reused.
        The Project row is locked so concurrent creates serialise.
        """
        if not self._state.adding:
            return super().save(*args, **kwargs)
        self.name = (self.name or "").strip().lower()
        with transaction.atomic():
            Project.objects.select_for_update().get(pk=self.project_id)
            highest = Asset.objects.filter(
                project_id=self.project_id, name=self.name
            ).aggregate(m=Max("sequence"))["m"]
            self.sequence = (highest or 0) + 1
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
    name = NameField(default="main")
    thumbnail = models.ImageField(upload_to="variations/", null=True, blank=True)

    # Track which CutUnits use this specific variation
    cuts = models.ManyToManyField(CutUnit, related_name="variations", blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["head", "number"], name="unique_variation_head_number"
            )
        ]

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
        """
        On create, assign number = 1 + highest number among the head's variations,
        soft-deleted ones included. The head Asset row is locked so concurrent
        creates serialise.
        """
        if not self._state.adding:
            return super().save(*args, **kwargs)
        with transaction.atomic():
            Asset.objects.select_for_update().get(pk=self.head_id)
            highest = Variation.objects.filter(head_id=self.head_id).aggregate(
                m=Max("number")
            )["m"]
            self.number = (highest or 0) + 1
            super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.head.name} - {self.name} ({self.variation})"
