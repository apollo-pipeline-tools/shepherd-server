from rest_framework import serializers

from core.serializers import (
    ClientHiddenFieldsMixin,
    ImmutableFieldsMixin,
    NameFieldsMixin,
    ScopedRelatedFieldsMixin,
)
from productions.models import (
    Asset,
    CutUnit,
    Project,
    Variation,
    asset_parent_errors,
    cutunit_hierarchy_errors,
)


class ProjectSerializer(
    ImmutableFieldsMixin, NameFieldsMixin, ClientHiddenFieldsMixin, serializers.ModelSerializer
):
    # files are filed under root_dir; moving it would orphan every stored path
    immutable_fields = ("root_dir",)
    # server paths, internal metadata and staff ids are not for clients
    client_hidden_fields = ("root_dir", "render_dir", "store_wip", "storage_mode", "metadata", "team")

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
            "store_wip",
            "storage_mode",
            "metadata",
            "avatar",
            "team",
            "task_types",
            "task_statuses",
        ]
        read_only_fields = ["id"]


class CutUnitSerializer(
    ScopedRelatedFieldsMixin, ImmutableFieldsMixin, NameFieldsMixin, ClientHiddenFieldsMixin, serializers.ModelSerializer
):
    client_hidden_fields = ("metadata",)
    immutable_fields = ("project",)  # file paths and numbering hang off the project
    scoped_fields = {  # noqa: RUF012
        "project": "productions.views.ProjectViewSet",
        "parent": "productions.views.CutUnitViewSet",
    }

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

    def validate(self, attrs):
        attrs = super().validate(attrs)
        # model.clean() isn't run by DRF, so mirror it here (merge with the instance on PATCH)
        def current(key):
            return attrs[key] if key in attrs else getattr(self.instance, key, None)

        project = current("project")
        errors = cutunit_hierarchy_errors(
            current("type"), current("parent"), project.pk if project else None
        )
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class AssetSerializer(
    ScopedRelatedFieldsMixin, ImmutableFieldsMixin, NameFieldsMixin, ClientHiddenFieldsMixin, serializers.ModelSerializer
):
    client_hidden_fields = ("metadata",)
    immutable_fields = ("project",)
    scoped_fields = {  # noqa: RUF012
        "project": "productions.views.ProjectViewSet",
        "parent": "productions.views.AssetViewSet",
    }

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
        # sequence is server-assigned; DRF would otherwise run the
        # (project, name, sequence) uniqueness check against its model default
        validators = []

    def validate(self, attrs):
        attrs = super().validate(attrs)
        # model.clean() isn't run by DRF, so mirror it here (merge with the instance on PATCH)
        def current(key):
            return attrs[key] if key in attrs else getattr(self.instance, key, None)

        project = current("project")
        errors = asset_parent_errors(
            current("parent"),
            project.pk if project else None,
            self.instance.pk if self.instance else None,
        )
        if errors:
            raise serializers.ValidationError(errors)
        return attrs


class VariationSerializer(
    ScopedRelatedFieldsMixin, ImmutableFieldsMixin, NameFieldsMixin, serializers.ModelSerializer
):
    immutable_fields = ("head",)
    scoped_fields = {"head": "productions.views.AssetViewSet"}  # noqa: RUF012

    class Meta:
        model = Variation
        fields = ["id", "head", "number", "name", "thumbnail", "cuts"]
        read_only_fields = ["id", "number", "cuts"]
        # number is server-assigned; skip DRF's (head, number) uniqueness check
        validators = []
