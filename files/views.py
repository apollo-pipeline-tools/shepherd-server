from argparse import Action

from django.core.exceptions import ValidationError as DjangoValidationError
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from core.filters import AccessScopeFilterBackend
from core.permissions import ActionTierPermission, IsAdminOrReadOnly, IsAuthorOrModerator
from core.services import scope_queryset
from files.bundles import ApplyFailedError, register_bundle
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
    VerificationFailedError,
    WipExistsError,
    WipStorageDisabledError,
    register_file,
    stage_blob,
    upload_file,
)
from files.storage import PROBE_NAME, ProductionPathError, ensure_probe
from django.conf import settings
from tasks.services import CLIENT_PLATFORMS, client_path, client_root
from tasks.models import Commit, Task, Version
from tasks.services import COMMIT_ROLES
from tasks.views import CommitViewSet, TaskViewSet, VersionViewSet


# roles that belong to the task and need no version or commit
TASK_ROLES = ("export", "resource")

UPLOAD_ERRORS = (
    WipStorageDisabledError,
    WipExistsError,
    PublishExistsError,
    PathConflictError,
)


def _upload_error_response(exc):
    """The response for an error raised by upload_file / register_file."""
    if isinstance(exc, WipStorageDisabledError):
        return Response(
            {"code": "wip_storage_disabled", "detail": str(exc)},
            status=status.HTTP_400_BAD_REQUEST,
        )
    code = {
        WipExistsError: "wip_exists",
        PublishExistsError: "publish_exists",
        PathConflictError: "path_conflict",
    }[type(exc)]
    return Response(
        {"code": code, "detail": str(exc), "existing_file": str(exc.existing_file.id)},
        status=status.HTTP_409_CONFLICT,
    )


def _resolve_upload_targets(request):
    """
    The task, version, commit and source file named in an upload or register body,
    each looked up within the user's scope (unknown or out of scope is a 404), as
    (task, version, commit, source); or a 400 Response for a missing id.
    """
    role = request.data.get("role")
    task = version = commit = None
    if request.data.get("task_id"):
        task = get_object_or_404(
            scope_queryset(request, Task.objects.all(), TaskViewSet),
            pk=request.data.get("task_id"),
        )
    elif role in TASK_ROLES:
        return Response(
            {"detail": f"task_id is required for {role} files."},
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
    elif version_id or role not in TASK_ROLES:
        # an export or resource may leave the version out (a resource takes none: 400 later). A version of another task is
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
    return task, version, commit, source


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
        "register": "staff",
        "staging": "staff",
        "download": "any",
    }

    @action(methods=["post"], detail=False, url_path="upload")
    def upload(self, request):
        targets = _resolve_upload_targets(request)
        if isinstance(targets, Response):
            return targets
        task, version, commit, source = targets
        role = request.data.get("role")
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
        except UPLOAD_ERRORS as exc:
            return _upload_error_response(exc)

        # 201 only when a row was created; a dedup hit or an in-place export update is 200
        created = outcome == "created"
        return Response(
            self.get_serializer(file_obj).data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )

    @action(methods=["post"], detail=False, url_path="staging")
    def staging(self, request):
        """
        Park bytes on the server for a later register (a remote user's bundle
        members). Multipart: file, hash. No database row; the staging_key is the
        handle. Unused blobs are cleared by `manage.py prune_staging`.
        """
        uploaded_file = request.FILES.get("file")
        if not uploaded_file:
            return Response(
                {"detail": "file is required."}, status=status.HTTP_400_BAD_REQUEST
            )
        try:
            key, size, digest = stage_blob(uploaded_file, request.data.get("hash"))
        except VerificationFailedError as exc:
            return Response(
                {"code": "verification_failed", "reason": exc.reason, "detail": str(exc)},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(
            {"staging_key": str(key), "size": size, "hash": digest},
            status=status.HTTP_201_CREATED,
        )

    @action(methods=["post"], detail=False, url_path="register")
    def register(self, request):
        """
        Like upload, but the client already wrote the bytes into the project folder
        as "<final filename>.<hex>.tmp"; the body carries size, hash and tmp_name
        instead of the file.
        """
        kind = request.data.get("kind") or "single"
        if getattr(request.user, "site", "studio") == "remote" and not (
            # remote users have no access to the share, so no temp files of their own;
            # a bundle from blobs they staged over HTTP is fine
            kind == "bundle"
            and request.data.get("staging_keys") is not None
            and request.data.get("tmp_names") is None
        ):
            return Response(
                {
                    "code": "remote_site",
                    "detail": "Users working remotely must use upload, or staging_keys for a bundle.",
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        if kind not in ("single", "bundle"):
            return Response(
                {"kind": ['Must be "single" or "bundle".']},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if kind == "bundle" and request.data.get("role") != "export":
            return Response(
                {"kind": ["Only exports can be bundles."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        targets = _resolve_upload_targets(request)
        if isinstance(targets, Response):
            return targets
        task, version, commit, source = targets
        try:
            if kind == "bundle":
                file_obj, outcome = register_bundle(
                    manifest=request.data.get("manifest"),
                    tmp_names=request.data.get("tmp_names"),
                    staging_keys=request.data.get("staging_keys"),
                    version=version,
                    task=task,
                    commit=commit,
                    source=source,
                    role=request.data.get("role"),
                    file_type_name=request.data.get("file_type_name"),
                    export_name=request.data.get("export_name"),
                    user=request.user,
                )
            else:
                file_obj, outcome = register_file(
                    tmp_name=request.data.get("tmp_name"),
                    size=request.data.get("size"),
                    declared_hash=request.data.get("hash"),
                    version=version,
                    task=task,
                    commit=commit,
                    source=source,
                    role=request.data.get("role"),
                    file_type_name=request.data.get("file_type_name"),
                    export_name=request.data.get("export_name"),
                    suffix=request.data.get("suffix"),
                    user=request.user,
                )
        except VerificationFailedError as exc:
            body = {"code": "verification_failed", "reason": exc.reason, "detail": str(exc)}
            if exc.member is not None:
                body["member"] = exc.member
            return Response(body, status=status.HTTP_409_CONFLICT)
        except ApplyFailedError as exc:
            return Response(
                {
                    "code": "apply_failed",
                    "detail": f"Could not apply the bundle: {exc}",
                    "file": str(exc.file.id) if exc.file is not None else None,
                },
                status=status.HTTP_409_CONFLICT,
            )
        except ProductionPathError as exc:
            return Response(
                {"code": "production_path_error", "detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except UPLOAD_ERRORS as exc:
            return _upload_error_response(exc)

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


class StorageViewSet(viewsets.GenericViewSet):
    """Where the production share is, as a client on a given platform sees it."""

    permission_classes = [permissions.IsAuthenticated, ActionTierPermission]
    action_tiers = {"list": "staff"}
    pagination_class = None

    def list(self, request):
        platform = request.query_params.get("platform")
        if platform not in CLIENT_PLATFORMS:
            return Response(
                {"detail": f"platform must be one of: {', '.join(CLIENT_PLATFORMS)}."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        try:
            client_root(platform)  # also refuses a platform with no configured root
        except DjangoValidationError as exc:
            return Response({"detail": exc.messages}, status=status.HTTP_400_BAD_REQUEST)
        token = ensure_probe()
        return Response(
            {
                "root": settings.CLIENT_STORAGE_ROOTS[platform],
                "probe_path": client_path(platform, PROBE_NAME),
                "token": token,
            }
        )
