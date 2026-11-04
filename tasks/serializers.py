from rest_framework import serializers

from core.serializers import (
    ClientHiddenFieldsMixin,
    ImmutableFieldsMixin,
    NameFieldsMixin,
    ScopedRelatedFieldsMixin,
)
from tasks.models import (
    PriorityLevel,
    TaskType,
    TaskStatus,
    Task,
    Version,
    Commit,
    Comment,
    CheckList,
)


class PriorityLevelSerializer(serializers.ModelSerializer):
    class Meta:
        model = PriorityLevel
        fields = ["id", "name", "rank", "color"]
        read_only_fields = ["id"]


class TaskTypeSerializer(NameFieldsMixin, serializers.ModelSerializer):
    class Meta:
        model = TaskType
        fields = [
            "id",
            "name",
            "short_name",
            "color",
            "department",
            "dcc_tool",
            "type",
            "storage_mode",
            "rank",
        ]
        read_only_fields = ["id"]


class TaskStatusSerializer(serializers.ModelSerializer):
    class Meta:
        model = TaskStatus
        fields = [
            "id",
            "name",
            "short_name",
            "color",
            "is_artist_allowed",
            "is_client_allowed",
            "priority",
        ]
        read_only_fields = ["id"]


class TaskSerializer(ScopedRelatedFieldsMixin, serializers.ModelSerializer):
    scoped_fields = {  # noqa: RUF012
        "cut_unit": "productions.views.CutUnitViewSet",
        "asset_variation": "productions.views.VariationViewSet",
    }

    class Meta:
        model = Task
        fields = [
            "id",
            "type",
            "cut_unit",
            "asset_variation",
            "assignee",
            "watcher",
            "status",
            "priority",
            "start_date",
            "end_date",
            "actual_start_date",
            "actual_end_date",
            "duration",
            "estimation",
            "thumbnail",
        ]
        # assignee/watcher change only through the assign/watch actions
        read_only_fields = ["id", "assignee", "watcher"]

    def validate(self, attrs):
        # Mirrors the model's CheckConstraint -- turns a raw 500 into a clean 400.
        cut_unit = attrs.get("cut_unit", getattr(self.instance, "cut_unit", None))
        asset_variation = attrs.get(
            "asset_variation", getattr(self.instance, "asset_variation", None)
        )
        if bool(cut_unit) == bool(asset_variation):
            raise serializers.ValidationError(
                "Exactly one of cut_unit or asset_variation must be set."
            )
        return attrs


class VersionSerializer(ClientHiddenFieldsMixin, serializers.ModelSerializer):
    # file ids include WIP files; clients see files only through /files/
    client_hidden_fields = ("files",)

    class Meta:
        model = Version
        fields = [
            "id",
            "version",
            "task",
            "person",
            "publish_status",
            "status",
            "saved_from",
            "library_instance",
            "files",
            "thumbnail",
        ]
        # task is set by reserve_version in the view, never through the serializer
        read_only_fields = ["id", "version", "task", "person", "publish_status", "files"]


class CommitSerializer(serializers.ModelSerializer):
    # the file this commit was saved from: its wip file's source (null if unknown)
    saved_from = serializers.SerializerMethodField()

    class Meta:
        model = Commit
        fields = [
            "id",
            "number",
            "task",
            "version",
            "message",
            "person",
            "metadata",
            "saved_from",
            "files",
        ]
        # task is set by reserve_commit in the view, never through the serializer
        read_only_fields = [
            "id", "number", "task", "version", "person", "saved_from", "files",
        ]

    def get_saved_from(self, commit):
        # a commit has one wip file; its source is what the commit was saved from
        wip = next(
            (f for f in commit.files.all() if f.role == "wip" and f.deleted_at is None),
            None,
        )
        return wip.source_id if wip else None


class CommentSerializer(
    ScopedRelatedFieldsMixin, ImmutableFieldsMixin, serializers.ModelSerializer
):
    scoped_fields = {  # noqa: RUF012
        "task": "tasks.views.TaskViewSet",
        "version": "tasks.views.VersionViewSet",
        "referenced_messages": "tasks.views.CommentViewSet",
        "mentioned_tasks": "tasks.views.TaskViewSet",
        "mentioned_versions": "tasks.views.VersionViewSet",
        "mentioned_assets": "productions.views.AssetViewSet",
        "mentioned_films": "productions.views.CutUnitViewSet",
    }
    immutable_fields = ("task", "version")

    class Meta:
        model = Comment
        fields = [
            "id",
            "task",
            "version",
            "text",
            "author",
            "message_type",
            "attachment",
            "status",
            "parent",
            "thread",
            "referenced_messages",
            "mentioned_users",
            "mentioned_tasks",
            "mentioned_versions",
            "mentioned_assets",
            "mentioned_films",
        ]
        read_only_fields = ["id", "author", "parent", "thread"]


class ChecklistSerializer(
    ScopedRelatedFieldsMixin, ImmutableFieldsMixin, serializers.ModelSerializer
):
    scoped_fields = {"task": "tasks.views.TaskViewSet"}  # noqa: RUF012
    immutable_fields = ("task",)

    class Meta:
        model = CheckList
        fields = ["id", "task", "description", "is_active", "assignee"]
        read_only_fields = ["id"]
