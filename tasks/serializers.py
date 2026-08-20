from rest_framework import serializers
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


class TaskTypeSerializer(serializers.ModelSerializer):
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


class TaskSerializer(serializers.ModelSerializer):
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
        read_only_fields = ["id"]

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


class VersionSerializer(serializers.ModelSerializer):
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
        read_only_fields = ["id", "version", "person", "publish_status", "files"]


class CommitSerializer(serializers.ModelSerializer):
    class Meta:
        model = Commit
        fields = ["id", "number", "task", "version", "message", "person", "metadata"]
        read_only_fields = ["id", "number", "version", "person"]


class CommentSerializer(serializers.ModelSerializer):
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


class ChecklistSerializer(serializers.ModelSerializer):
    class Meta:
        model = CheckList
        fields = ["id", "task", "description", "is_active", "assignee"]
        read_only_fields = ["id"]
