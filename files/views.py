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
from files.services import PathConflictError, PublishExistsError, upload_file
from tasks.models import Version
from tasks.views import VersionViewSet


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
    queryset = File.objects.all()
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
        version = get_object_or_404(
            scope_queryset(request, Version.objects.all(), VersionViewSet),
            pk=request.data.get("version_id"),
        )
        uploaded_file = request.FILES.get("file")
        if not uploaded_file:
            return Response(
                {"detail": "file is required."}, status=status.HTTP_400_BAD_REQUEST
            )

        try:
            file_obj = upload_file(
                uploaded_file=uploaded_file,
                version=version,
                role=request.data.get("role"),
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

        return Response(
            self.get_serializer(file_obj).data, status=status.HTTP_201_CREATED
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
