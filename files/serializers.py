from rest_framework import serializers

from files.models import File


class FileSerializer(serializers.ModelSerializer):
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
            "storage_type",
            "upload_status",
            "save_status",
            "uploaded_by",
        ]
