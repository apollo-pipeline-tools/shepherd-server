from rest_framework import serializers

from core.serializers import ClientHiddenFieldsMixin
from files.models import File, FileType, LinkFile, Annotation


class FileTypeSerializer(serializers.ModelSerializer):
    class Meta:
        model = FileType
        fields = ["id", "name", "extensions", "package"]
        read_only_fields = ["id"]


class FileSerializer(ClientHiddenFieldsMixin, serializers.ModelSerializer):
    # the origin may be a staff-only file (a wip scene), so clients get no id for it
    client_hidden_fields = ("source",)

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
            "storage_mode",
            "upload_status",
            "save_status",
            "uploaded_by",
            "task",
            "source",
        ]
        read_only_fields = fields  # It's entirely read only because the record is created using the upload_file method


class LinkFileSerializer(serializers.ModelSerializer):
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


class AnnotationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Annotation
        fields = ["id", "file", "annotations"]
        read_only_fields = ["id"]
