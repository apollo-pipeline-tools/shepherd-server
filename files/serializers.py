from rest_framework import serializers

from core.serializers import ImmutableFieldsMixin, ScopedRelatedFieldsMixin
from files.models import File, FileType, LinkFile, Annotation


class FileTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = FileType
        fields = ["id", "name", "extensions", "package"]
        read_only_fields = ["id"]


class FileSerializer(serializers.ModelSerializer):
    # clients see `source` only when it points at a publish or master file; the
    # origin may be a staff-only file (a wip scene), and then they get null
    CLIENT_SOURCE_ROLES = ("publish", "master")

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        if getattr(getattr(request, "user", None), "is_client", False):
            source = instance.source
            if source is None or source.deleted_at or source.role not in self.CLIENT_SOURCE_ROLES:
                data["source"] = None
        return data

    class Meta:
        model = File
        fields = [
            "id",
            "name",
            "path",
            "size",
            "hash",
            "type",
            "role",
            "suffix",
            "export_name",
            "kind",
            "manifest",
            "storage_mode",
            "upload_status",
            "save_status",
            "uploaded_by",
            "task",
            "source",
        ]
        read_only_fields = fields  # It's entirely read only because the record is created using the upload_file method


class LinkFileSerializer(ScopedRelatedFieldsMixin, serializers.ModelSerializer):
    # both ends must be files the user can see; an out-of-scope id is the usual 400
    scoped_fields = {  # noqa: RUF012
        "source": "files.views.FileViewSet",
        "target": "files.views.FileViewSet",
    }

    class Meta:
        model = LinkFile
        fields = ["id", "source", "target", "metadata"]
        read_only_fields = ["id"]

    def validate(self, attrs):
        source = attrs.get("source", getattr(self.instance, "source", None))
        target = attrs.get("target", getattr(self.instance, "target", None))
        if source and target and source == target:
            raise serializers.ValidationError("A file cannot link to itself.")
        return attrs


class AnnotationSerializer(
    ScopedRelatedFieldsMixin, ImmutableFieldsMixin, serializers.ModelSerializer
):
    scoped_fields = {"file": "files.views.FileViewSet"}  # noqa: RUF012
    immutable_fields = ("file",)

    class Meta:
        model = Annotation
        fields = ["id", "file", "annotations", "author"]
        # the author is the requesting user, set in the view
        read_only_fields = ["id", "author"]
