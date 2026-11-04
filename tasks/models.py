from django.db import models
from django.db.models import Q, CheckConstraint
from core.fields import NameField
from core.models import BaseModel
from django.core.exceptions import ValidationError


class PriorityLevel(BaseModel):
    """Studio-defined priority levels for tasks."""

    name = models.TextField()
    rank = models.IntegerField()
    color = models.CharField(max_length=7)

    def __str__(self):
        return self.name


class TaskType(BaseModel):
    """Defines a category of work (e.g. Modeling, Animation)."""

    name = models.TextField()
    short_name = NameField()
    color = models.CharField(max_length=7)
    department = models.ForeignKey(
        "users.Department", on_delete=models.CASCADE, related_name="task_types"
    )
    dcc_tool = models.CharField(max_length=100)

    TYPE_CHOICES = [
        ("build", "Build"),
        ("production", "Production"),
    ]
    type = models.CharField(max_length=20, choices=TYPE_CHOICES)

    # Overrides the project default storage mode
    storage_mode = models.CharField(max_length=10, blank=True)
    rank = models.IntegerField()

    def __str__(self):
        return self.name


class TaskStatus(BaseModel):
    """Studio-defined task statuses."""

    name = models.TextField()
    short_name = models.TextField()
    color = models.CharField(max_length=7)
    is_artist_allowed = models.BooleanField(default=True)
    is_client_allowed = models.BooleanField(default=False)
    priority = models.IntegerField()

    def __str__(self):
        return self.name


class Task(BaseModel):
    """The central unit of production work."""

    type = models.ForeignKey(TaskType, on_delete=models.PROTECT, related_name="tasks")

    # A task belongs to either a CutUnit OR an AssetVariation
    cut_unit = models.ForeignKey(
        "productions.CutUnit",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="tasks",
    )
    asset_variation = models.ForeignKey(
        "productions.Variation",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="tasks",
    )

    assignee = models.ManyToManyField(
        "users.User", related_name="assigned_tasks", blank=True
    )
    watcher = models.ManyToManyField(
        "users.User", related_name="watched_tasks", blank=True
    )

    status = models.ForeignKey(
        TaskStatus, on_delete=models.PROTECT, related_name="tasks"
    )
    priority = models.ForeignKey(
        PriorityLevel, on_delete=models.PROTECT, related_name="tasks"
    )

    start_date = models.DateTimeField(null=True, blank=True)
    end_date = models.DateTimeField(null=True, blank=True)
    actual_start_date = models.DateTimeField(null=True, blank=True)
    actual_end_date = models.DateTimeField(null=True, blank=True)

    duration = models.FloatField(null=True, blank=True)
    estimation = models.FloatField(null=True, blank=True)
    thumbnail = models.ImageField(upload_to="tasks/", null=True, blank=True)

    class Meta:
        constraints = [
            CheckConstraint(
                condition=(
                    Q(cut_unit__isnull=False, asset_variation__isnull=True)
                    | Q(cut_unit__isnull=True, asset_variation__isnull=False)
                ),
                name="cut_or_asset_required",
            )
        ]

    @property
    def parent(self):
        """Returns whichever parent entity is set."""
        return self.cut_unit or self.asset_variation

    @property
    def project(self):
        """Traverses the parent to return the owning project."""
        return self.parent.project if self.parent else None

    @property
    def task_type_code(self):
        """Returns task_type short_name for the naming service."""
        return self.type.short_name

    @property
    def subscribers(self):
        """Union of assignees and watchers."""
        return self.assignee.all() | self.watcher.all()

    def __str__(self):
        parent_name = self.parent.name if self.parent else "Unknown"
        return f"{parent_name} - {self.type.name}"


class Version(BaseModel):
    """A published result for a task, visible to supervisors/directors."""

    version = models.IntegerField()
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="versions")
    person = models.ForeignKey(
        "users.User", on_delete=models.PROTECT, related_name="versions"
    )

    PUBLISH_STATUS_CHOICES = [
        ("pending", "Pending"),
        ("complete", "Complete"),
        ("failed", "Failed"),
    ]
    publish_status = models.CharField(
        max_length=20, choices=PUBLISH_STATUS_CHOICES, default="pending"
    )
    status = models.ForeignKey(
        TaskStatus,
        on_delete=models.PROTECT,
        related_name="versions",
        null=True,
        blank=True,
    )

    # Preserves lineage if branched from an older version
    saved_from = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="branches",
    )

    # Bridge to the planned Asset Library
    library_instance = models.IntegerField(null=True, blank=True)

    # Lazy reference to the File model we will build next
    files = models.ManyToManyField("files.File", related_name="versions", blank=True)
    thumbnail = models.ImageField(upload_to="versions/", null=True, blank=True)

    def __str__(self):
        return f"{self.task} - v{self.version:03d}"

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["task", "version"], name="unique_task_version_number"
            )
        ]


class Commit(BaseModel):
    """A work-in-progress save, equivalent to a local git commit."""

    number = models.IntegerField()
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="commits")

    # Null until pushed/published
    version = models.ForeignKey(
        Version,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="commits",
    )

    message = models.TextField(blank=True)
    person = models.ForeignKey(
        "users.User", on_delete=models.PROTECT, related_name="commits"
    )

    # The commit's wip file (exactly one, enforced in files.services) plus its exports
    # and previews. Same style as Version.files.
    files = models.ManyToManyField("files.File", related_name="commits", blank=True)

    # Snapshot of filename, path, size at save time
    metadata = models.JSONField(default=dict, blank=True)
    # is_abandoned = models.BooleanField(default=False)

    @property
    def is_pushed(self):
        """Computed property replacing the old stored boolean field."""
        return self.version_id is not None

    def __str__(self):
        return f"{self.task} - Commit {self.number}"

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["task", "number"], name="unique_task_commit_number"
            )
        ]


class Comment(BaseModel):
    """Threaded comments parented to a Task, optionally linked to a specific Version."""

    # Task is strictly required
    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="comments")

    # Version is optional
    version = models.ForeignKey(
        Version,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="comments",
    )

    text = models.TextField()
    author = models.ForeignKey(
        "users.User", on_delete=models.CASCADE, related_name="authored_comments"
    )

    MESSAGE_TYPES = [
        ("message", "Message"),
        ("feedback", "Feedback"),
        ("publish", "Publish"),
    ]
    message_type = models.CharField(
        max_length=20, choices=MESSAGE_TYPES, default="message"
    )

    # (Lazy references to files app)
    attachment = models.ManyToManyField(
        "files.File", related_name="comment_attachments", blank=True
    )
    status = models.ForeignKey(
        TaskStatus,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="status_comments",
    )

    # Threading references
    parent = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="replies"
    )
    thread = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="thread_replies",
    )

    # Mentions
    referenced_messages = models.ManyToManyField("self", blank=True)
    mentioned_users = models.ManyToManyField(
        "users.User", related_name="mentions", blank=True
    )
    mentioned_tasks = models.ManyToManyField(Task, related_name="mentions", blank=True)
    mentioned_versions = models.ManyToManyField(
        Version, related_name="mentions", blank=True
    )
    mentioned_assets = models.ManyToManyField(
        "productions.Asset", related_name="mentions", blank=True
    )
    mentioned_films = models.ManyToManyField(
        "productions.CutUnit", related_name="mentions", blank=True
    )

    is_client_visible = models.BooleanField(default=False)

    def clean(self):
        """Guardrail: Ensure that if a version is set, it belongs to the same task."""
        super().clean()
        if self.version and self.version.task_id != self.task_id:
            raise ValidationError("The comment's task must match the version's task.")

    def save(self, *args, **kwargs):
        self.full_clean()
        super().save(*args, **kwargs)

    def __str__(self):
        context = f"v{self.version.version}" if self.version else "Task"
        return f"Comment by {self.author} on {self.task} ({context})"


class CheckList(BaseModel):
    """Discrete items that must be completed before the task can be marked done."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="checklists")
    description = models.TextField()
    is_active = models.BooleanField(default=True)
    assignee = models.ManyToManyField(
        "users.User", related_name="assigned_checklists", blank=True
    )

    def __str__(self):
        return f"Checklist for {self.task}"


class TaskReference(BaseModel):
    """Reference material attached to a task providing context for the work."""

    task = models.ForeignKey(Task, on_delete=models.CASCADE, related_name="references")
    attachments = models.ManyToManyField(
        "files.File", related_name="task_references", blank=True
    )
    text = models.TextField(blank=True)

    def __str__(self):
        return f"Reference for {self.task}"


class DCCPreset(BaseModel):
    """
    DCC application startup configuration scoped to a project and task type.
    Renamed from Preferences per the technical debt cleanup.
    """

    software = models.CharField(max_length=100)
    project = models.ForeignKey(
        "productions.Project", on_delete=models.CASCADE, related_name="dcc_presets"
    )
    preferences = models.JSONField(default=dict, blank=True)
    task_type = models.ManyToManyField(TaskType, related_name="dcc_presets", blank=True)
    extensions = models.JSONField(default=list, blank=True)

    def __str__(self):
        return f"{self.software} Preset for {self.project.code}"


class VersionCounter(BaseModel):
    task = models.OneToOneField(
        Task, on_delete=models.CASCADE, related_name="version_counter"
    )
    current = models.PositiveIntegerField(default=0)


class CommitCounter(BaseModel):
    task = models.OneToOneField(
        Task, on_delete=models.CASCADE, related_name="commit_counter"
    )
    current = models.PositiveIntegerField(default=0)
