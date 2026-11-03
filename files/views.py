from argparse import Action

from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from core.filters import AccessScopeFilterBackend
from core.permissions import IsAdminOrReadOnly, ActionTierPermission
from core.services import scope_queryset
from files.models import Annotation, File, FileType, LinkFile
from files.serializers import (
    AnnotationSerializer,
    FileSerializer,
    FileTypeSerializer,
    LinkFileSerializer,
)
from files.services import (
    PathConflictError,
    PublishExistsError,
    upload_file,
)
from tasks.models import Task, Version
from tasks.views import TaskViewSet, VersionViewSet


class FileTypeViewSet(viewsets.ModelViewSet):
    queryset = FileType.objects.all()
    serializer_class = FileTypeSerializer
    permission_classes = [
        permissions.IsAuthenticated,
        IsAdminOrReadOnly,
        ActionTierPermission,
    ]
    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "admin",
        "update": "admin",
        "destroy": "admin",
    }


class FileViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    queryset = File.objects.all().order_by("-created_at", "id")
    serializer_class = FileSerializer
    permission_classes = [permissions.IsAuthenticated, ActionTierPermission]
    filter_backends = [DjangoFilterBackend, AccessScopeFilterBackend]
    filterset_fields = ["type", "role", "upload_status"]
    client_project_lookup_paths = [
        "task__cut_unit__project",
        "task__asset_variation__head__project",
    ]
    client_extra_filter = {
        "role__in": ["publish", "master"],
        "task__status__is_client_allowed": True,
    }
    action_tiers = {
        "list": "any",
        "retrieve": "any",
        "upload": "staff",
        "download": "any",
    }

    @action(methods=["post"], detail=False, url_path="upload")
    def upload(self, request):
        role = request.data.get("role")
        task = version = None
        if request.data.get("task_id"):
            task = get_object_or_404(
                scope_queryset(request, Task.objects.all(), TaskViewSet),
                pk=request.data.get("task_id"),
            )
        elif role == "export":
            return Response(
                {"detail": "task_id is required for exports."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if request.data.get("version_id") or role != "export":
            # only exports may leave the version out. A version of another task is
            # a 404, same as an unknown one.
            versions = scope_queryset(request, Version.objects.all(), VersionViewSet)
            if task is not None:
                versions = versions.filter(task=task)
            version = get_object_or_404(versions, pk=request.data.get("version_id"))
        uploaded_file = request.FILES.get("file")
        if not uploaded_file:
            return Response(
                {"detail": "file is required."}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            file_obj, outcome = upload_file(
                uploaded_file=uploaded_file,
                version=version,
                task=task,
                role=role,
                file_type_name=request.data.get("file_type_name"),
                declared_hash=request.data.get("hash"),
                export_name=request.data.get("export_name"),
                suffix=request.data.get("suffix"),
                user=request.user,
            )
        except PublishExistsError as exc:
            return Response(
                {
                    "code": "publish_exists",
                    "detail": str(exc),
                    "existing_file": str(exc.existing_file.id),
                },
                status=status.HTTP_409_CONFLICT,
            )
        except PathConflictError as exc:
            return Response(
                {
                    "code": "path_conflict",
                    "detail": str(exc),
                    "existing_file": str(exc.existing_file.id),
                },
                status=status.HTTP_409_CONFLICT,
            )

        # 201 for a new row; 200 when nothing new was made (an export rewritten in
        # place, or an identical export already there). Other roles keep answering
        # 201 for an identical re-upload.
        created = outcome == "created" or (outcome == "unchanged" and role != "export")
        return Response(
            self.get_serializer(file_obj).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(methods=["get"], detail=True)
    def download(self, request, pk=None):
        """Planned -- depends on the nginx service, not in docker-compose yet (Tier 3)."""
        return Response(
            {"detail": "Not implemented."}, status=status.HTTP_501_NOT_IMPLEMENTED
        )


class LinkFileViewSet(viewsets.ModelViewSet):
    queryset = LinkFile.objects.all()
    serializer_class = LinkFileSerializer
    permission_classes = [permissions.IsAuthenticated, ActionTierPermission]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["source", "target"]
    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "staff",
        "update": "staff",
        "destroy": "staff",
    }


class AnnotationViewSet(viewsets.ModelViewSet):
    queryset = Annotation.objects.all()
    serializer_class = AnnotationSerializer
    permission_classes = [permissions.IsAuthenticated, ActionTierPermission]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["file"]
    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "staff",
        "update": "staff",
        "destroy": "staff",
    }
