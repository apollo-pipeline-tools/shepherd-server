from os import read

from rest_framework import serializers
from productions.models import Project, CutUnit, Asset, Variation


class ProjectSerializer(serializers.ModelSerializer):
    class Meta:
        model = Project
        fields = [
            "id",
            "name",
            "code",
            "production_type",
            "production_style",
            "status",
            "start_date",
            "end_date",
            "root_dir",
            "render_dir",
            "storage_mode",
            "metadata",
            "avatar",
            "team",
            "task_types",
            "task_statuses",
        ]
        read_only_fields = ["id"]


class CutUnitSerializer(serializers.ModelSerializer):
    class Meta:
        model = CutUnit
        fields = [
            "id",
            "project",
            "name",
            "type",
            "parent",
            "location",
            "start_frame",
            "end_frame",
            "description",
            "thumbnail",
            "metadata",
        ]
        read_only_fields = ["id"]


class AssetSerializer(serializers.ModelSerializer):
    class Meta:
        model = Asset
        fields = [
            "id",
            "project",
            "name",
            "type",
            "sequence",
            "parent",
            "description",
            "thumbnail",
            "metadata",
        ]
        read_only_fields = ["id", "sequence"]


class VariationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Variation
        fields = ["id", "head", "number", "name", "thumbnail", "cuts"]
        read_only_fields = ["id", "number", "cuts"]
