from argparse import Action

from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from core.filters import AccessScopeFilterBackend
from core.permissions import ActionTierPermission, IsAdminOrReadOnly, IsAuthorOrModerator
from core.services import scope_queryset
from files.filters import FileFilter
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
    WipExistsError,
    WipStorageDisabledError,
    upload_file,
)
from tasks.models import Commit, Task, Version
from tasks.services import COMMIT_ROLES
from tasks.views import CommitViewSet, TaskViewSet, VersionViewSet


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
    queryset = File.objects.all().select_related("source").order_by("-created_at", "id")
    serializer_class = FileSerializer
    permission_classes = [permissions.IsAuthenticated, ActionTierPermission]
    filter_backends = [DjangoFilterBackend, AccessScopeFilterBackend]
    filterset_class = FileFilter  # also ?task=, ?cut_unit=, ?asset_variation=; ?source= lists what was made from a file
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
        task = version = commit = None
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
        version_id = request.data.get("version_id")
        commit_id = request.data.get("commit_id")
        if role in COMMIT_ROLES or (role == "export" and commit_id):
            # wip files and previews belong to a commit (which fixes the task), exports
            # may. A commit of another task is a 404, like an unknown one.
            if role == "export" and version_id:
                return Response(
                    {"detail": "An export takes a version_id or a commit_id, not both."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if role == "preview" and version_id:
                return Response(
                    {"detail": "A preview belongs to a commit; use commit_id, not version_id."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            if not commit_id:
                return Response(
                    {"detail": f"commit_id is required for {role} files."},
                    status=status.HTTP_400_BAD_REQUEST,
                )
            commits = scope_queryset(request, Commit.objects.all(), CommitViewSet)
            if task is not None:
                commits = commits.filter(task=task)
            commit = get_object_or_404(commits, pk=commit_id)
        elif version_id or role != "export":
            # an export may leave the version out. A version of another task is
            # a 404, same as an unknown one.
            versions = scope_queryset(request, Version.objects.all(), VersionViewSet)
            if task is not None:
                versions = versions.filter(task=task)
            version = get_object_or_404(versions, pk=version_id)
        source = None
        if request.data.get("source_file_id"):
            # the file this upload was made from; unknown or out of scope is a 404
            source = get_object_or_404(
                scope_queryset(
                    request, File.objects.filter(deleted_at__isnull=True), FileViewSet
                ),
                pk=request.data.get("source_file_id"),
            )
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
                commit=commit,
                source=source,
                role=role,
                file_type_name=request.data.get("file_type_name"),
                declared_hash=request.data.get("hash"),
                export_name=request.data.get("export_name"),
                suffix=request.data.get("suffix"),
                user=request.user,
            )
        except WipStorageDisabledError as exc:
            return Response(
                {"code": "wip_storage_disabled", "detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except WipExistsError as exc:
            return Response(
                {
                    "code": "wip_exists",
                    "detail": str(exc),
                    "existing_file": str(exc.existing_file.id),
                },
                status=status.HTTP_409_CONFLICT,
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

        # 201 only when a row was created; a dedup hit or an in-place export update is 200
        created = outcome == "created"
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
    queryset = LinkFile.objects.all().order_by("-created_at", "id")
    serializer_class = LinkFileSerializer
    permission_classes = [permissions.IsAuthenticated, ActionTierPermission]
    filter_backends = [DjangoFilterBackend, AccessScopeFilterBackend]
    filterset_fields = ["source", "target"]
    # scoped through the linking file's task, like FileViewSet (staff-only, so no client filter)
    client_project_lookup_paths = [
        "source__task__cut_unit__project",
        "source__task__asset_variation__head__project",
    ]
    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "staff",
        "update": "staff",
        "destroy": "staff",
    }


class AnnotationViewSet(viewsets.ModelViewSet):
    queryset = Annotation.objects.all().order_by("-created_at", "id")
    serializer_class = AnnotationSerializer
    # any staff member in the project can view and create; edit is author-only,
    # delete is author or supervisor
    permission_classes = [
        permissions.IsAuthenticated,
        ActionTierPermission,
        IsAuthorOrModerator,
    ]
    filter_backends = [DjangoFilterBackend, AccessScopeFilterBackend]
    filterset_fields = ["file"]
    client_project_lookup_paths = [
        "file__task__cut_unit__project",
        "file__task__asset_variation__head__project",
    ]

    def perform_create(self, serializer):
        serializer.save(author=self.request.user)
    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "staff",
        "update": "staff",
        "destroy": "staff",
    }
