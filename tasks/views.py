from django.core.exceptions import ValidationError
from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import mixins, permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.response import Response

from core.filters import AccessScopeFilterBackend
from core.mixins import idempotent
from core.permissions import (
    ActionTierPermission,
    IsAuthorOrModerator,
)
from core.services import scope_queryset
from files.serializers import FileSerializer
from files.storage import STAGING_DIR_NAME, ensure_staging_dir, transfer_tmp_location
from tasks.models import (
    CheckList,
    Comment,
    Commit,
    PriorityLevel,
    Task,
    TaskStatus,
    TaskType,
    Version,
)
from tasks.serializers import (
    ChecklistSerializer,
    CommentSerializer,
    CommitSerializer,
    PriorityLevelSerializer,
    TaskSerializer,
    TaskStatusSerializer,
    TaskTypeSerializer,
    VersionSerializer,
)
from tasks.services import (
    CLIENT_PLATFORMS,
    COMMIT_ROLES,
    client_absolute_path,
    client_path,
    assign_task,
    finalize_publish,
    generate_path,
    CommitHasFilesError,
    SourceMismatchError,
    InvalidCommitError,
    UnknownFilesError,
    delete_commit,
    PublishNotReadyError,
    point_master,
    reserve_commit,
    reserve_version,
    subscribe_multiple_users,
    subscribe_single_user,
    unassign_task,
    unsubscribe_multiple_users,
)


class PriorityLevelViewSet(viewsets.ModelViewSet):
    queryset = PriorityLevel.objects.all()
    serializer_class = PriorityLevelSerializer
    permission_classes = [
        permissions.IsAuthenticated,
        ActionTierPermission,
    ]
    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "admin",
        "update": "admin",
        "partial_update": "admin",
        "destroy": "admin",
    }


class TaskTypeViewSet(viewsets.ModelViewSet):
    queryset = TaskType.objects.all()
    serializer_class = TaskTypeSerializer
    permission_classes = [
        permissions.IsAuthenticated,
        ActionTierPermission,
    ]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ["department", "type"]
    action_tiers = {
        "list": "any",
        "retrieve": "any",
        "create": "admin",
        "update": "admin",
        "partial_update": "admin",
        "destroy": "admin",
    }


class TaskStatusViewSet(viewsets.ModelViewSet):
    queryset = TaskStatus.objects.all()
    serializer_class = TaskStatusSerializer
    permission_classes = [
        permissions.IsAuthenticated,
        ActionTierPermission,
    ]
    filter_backends = [DjangoFilterBackend, OrderingFilter, AccessScopeFilterBackend]

    action_tiers = {
        "list": "any",
        "retrieve": "any",
        "create": "admin",
        "update": "admin",
        "partial_update": "admin",
        "destroy": "admin",
    }
    client_extra_filter = {  # noqa: RUF012
        "status__is_client_allowed": True,
    }


class TaskViewSet(viewsets.ModelViewSet):
    queryset = (
        Task.objects.all()
        .select_related("cut_unit", "asset_variation")
        .prefetch_related("assignee", "watcher")
        .order_by("-created_at", "id")
    )
    serializer_class = TaskSerializer
    permission_classes = [permissions.IsAuthenticated, ActionTierPermission]
    filter_backends = [DjangoFilterBackend, OrderingFilter, AccessScopeFilterBackend]
    filterset_fields = ["cut_unit", "asset_variation", "status", "assignee"]
    ordering_fields = ["start_date", "end_date", "created_at"]
    client_project_lookup_paths = [  # noqa: RUF012
        "cut_unit__project",
        "asset_variation__head__project",
    ]
    client_extra_filter = {  # noqa: RUF012
        "status__is_client_allowed": True,
    }
    action_tiers = {
        "list": "any",
        "retrieve": "any",
        "create": "supervisor",
        "update": "staff",
        "partial_update": "staff",
        "destroy": "supervisor",
        "assign": "cap:assign_tasks",
        "watch": "staff",
        "generate_path_action": "staff",
        "publish": "staff",
        "master": "supervisor",
    }

    @action(detail=True, methods=["post"])
    def assign(self, request, pk=None):
        # needs is_supervisor or the assign_tasks capability, self-assignment included
        task = self.get_object()
        add_ids = request.data.get("add", [])
        remove_ids = request.data.get("remove", [])

        if add_ids:
            assign_task(task, user_ids=add_ids)
        if remove_ids:
            unassign_task(task, user_ids=remove_ids)
        return Response(TaskSerializer(task).data)

    @action(detail=True, methods=["post"])
    def watch(self, request, pk=None):
        """Gated to supervisors --
        letting anyone subscribe other people to things they didn't ask
        for is a different, more sensitive action than subscribing yourself.
        """
        task = self.get_object()
        add_ids = request.data.get("add")
        remove_ids = request.data.get("remove")
        if add_ids is None and remove_ids is None:
            watching = subscribe_single_user(task, request.user)
            return Response({"watching": watching})

        if not request.user.is_supervisor:
            return Response(status=status.HTTP_403_FORBIDDEN)

        if add_ids:
            subscribe_multiple_users(task, add_ids)
        if remove_ids:
            unsubscribe_multiple_users(task, remove_ids)

        return Response({"watcher": [user.id for user in task.watcher.all()]})

    @action(detail=True, methods=["post"], url_path="generate-path")
    def generate_path_action(self, request, pk=None):
        task = self.get_object()
        role = request.data.get("role")
        version = commit = None
        if request.data.get("version_id") or role not in (
            "export",
            "resource",
            *COMMIT_ROLES,
        ):
            # exports, resources, wip files and previews don't need a version; every other role does
            version = get_object_or_404(
                Version, pk=request.data.get("version_id"), task=task
            )
        if role in COMMIT_ROLES and not request.data.get("commit_id"):
            return Response(
                {"detail": f"commit_id is required for {role} files."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if request.data.get("commit_id") and role in ("export", *COMMIT_ROLES):
            commit = get_object_or_404(
                Commit, pk=request.data.get("commit_id"), task=task
            )
        platform = request.data.get("platform")
        if platform and platform not in CLIENT_PLATFORMS:
            return Response(
                {"detail": f"platform must be one of: {', '.join(CLIENT_PLATFORMS)}."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        result = generate_path(
            version=version,
            task=task,
            commit=commit,
            role=role,
            ext=request.data.get("file_type"),
            export_name=request.data.get("export_name"),
            suffix=request.data.get("suffix"),
        )
        if platform:
            result["absolute_path"] = client_absolute_path(
                task.project, result["path"], platform
            )
            if transfer_tmp_location() == "staging":
                # where the client writes temp files for register
                ensure_staging_dir()
                result["tmp_dir"] = client_path(platform, STAGING_DIR_NAME)
        # direct = write to the share and register; http = upload the bytes
        share_ok = str(request.data.get("share_ok", "")).lower() in ("true", "1", "yes")
        result["method"] = (
            "direct"
            if getattr(request.user, "site", "studio") == "studio"
            and share_ok
            and platform
            else "http"
        )
        return Response(result)

    @action(detail=True, methods=["post"])
    @idempotent
    def publish(self, request, pk=None):
        task = self.get_object()
        version = get_object_or_404(
            Version, pk=request.data.get("version_id"), task=task
        )
        try:
            version = finalize_publish(
                version,
                request.data.get("file_ids", []),
                commit_id=request.data.get("commit_id"),
            )
        except (InvalidCommitError, UnknownFilesError) as e:
            return Response(
                {"detail": " ".join(e.messages), "code": e.code},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except SourceMismatchError as e:
            return Response(
                {"code": "source_mismatch", "detail": str(e)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except ValidationError as e:
            # files_not_ready, commit_linked; anything else keeps the generic code
            return Response(
                {"detail": " ".join(e.messages), "code": e.code or "invalid"},
                status=status.HTTP_409_CONFLICT,
            )
        return Response(VersionSerializer(version).data)

    @action(detail=True, methods=["post"])
    def master(self, request, pk=None):
        """Roll the task's master back (or forward) to a chosen published version."""
        task = self.get_object()
        version = get_object_or_404(
            Version, pk=request.data.get("version_id"), task=task
        )
        try:
            master = point_master(version, manual=True)
        except PublishNotReadyError as e:
            return Response(
                {"detail": str(e), "code": e.code}, status=status.HTTP_409_CONFLICT
            )
        return Response(FileSerializer(master).data)


class VersionViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    queryset = Version.objects.all().order_by("-version", "id")
    serializer_class = VersionSerializer
    permission_classes = [permissions.IsAuthenticated, ActionTierPermission]
    filter_backends = [DjangoFilterBackend, OrderingFilter, AccessScopeFilterBackend]
    filterset_fields = ["task"]
    ordering_fields = ["version", "created_at"]
    action_tiers = {
        "list": "any",
        "retrieve": "any",
        "create": "staff",
        "update": "supervisor",
        "partial_update": "supervisor",
        "files": "staff",
        "export_to_library": "supervisor",
    }
    client_project_lookup_paths = [  # noqa: RUF012
        "task__cut_unit__project",
        "task__asset_variation__head__project",
    ]
    client_extra_filter = {  # noqa: RUF012
        "task__status__is_client_allowed": True,
        "files__role__in": ["publish", "master"],
    }

    @idempotent
    def create(self, request, *args, **kwargs):
        task = get_object_or_404(
            scope_queryset(request, Task.objects.all(), TaskViewSet),
            pk=request.data.get("task"),
        )
        version = reserve_version(task=task, person=request.user)
        return Response(VersionSerializer(version).data, status=status.HTTP_201_CREATED)

    @action(detail=True, methods=["get"])
    def files(self, request, pk=None):
        version = self.get_object()
        from files.serializers import FileSerializer

        return Response(FileSerializer(version.files.all(), many=True).data)

    @action(detail=True, methods=["post"], url_path="export-to-library")
    def export_to_library(self, request, pk=None):
        return Response(
            {"detail": "Not implemented."}, status=status.HTTP_501_NOT_IMPLEMENTED
        )


class CommitViewSet(viewsets.ModelViewSet):
    queryset = (
        Commit.objects.all().prefetch_related("files").order_by("-created_at", "id")
    )
    serializer_class = CommitSerializer
    permission_classes = [
        permissions.IsAuthenticated,
        ActionTierPermission,
        IsAuthorOrModerator,
    ]
    author_field = "person"  # for IsAuthorOrModerator: edit by author, delete by author or supervisor
    filter_backends = [DjangoFilterBackend, OrderingFilter, AccessScopeFilterBackend]
    filterset_fields = ["task"]
    ordering_fields = ["number", "created_at"]
    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "staff",
        "update": "staff",
        "destroy": "staff",
    }
    client_project_lookup_paths = [  # noqa: RUF012
        "task__cut_unit__project",
        "task__asset_variation__head__project",
    ]
    client_extra_filter = {  # noqa: RUF012
        "task__status__is_client_allowed": True,
    }

    @idempotent
    def create(self, request, *args, **kwargs):
        task = get_object_or_404(
            scope_queryset(request, Task.objects.all(), TaskViewSet),
            pk=request.data.get("task"),
        )
        commit = reserve_commit(
            task=task,
            person=request.user,
            message=request.data.get("message", ""),
            metadata=request.data.get("metadata", {}),
        )
        return Response(CommitSerializer(commit).data, status=status.HTTP_201_CREATED)

    def destroy(self, request, *args, **kwargs):
        # commits are hard-deleted; one that still holds wip/preview files is refused
        commit = self.get_object()
        try:
            delete_commit(commit)
        except CommitHasFilesError as exc:
            return Response(
                {
                    "code": "commit_has_files",
                    "detail": str(exc),
                    "files": [str(f.id) for f in exc.files],
                },
                status=status.HTTP_409_CONFLICT,
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class CommentViewSet(viewsets.ModelViewSet):
    queryset = (
        Comment.objects.all()
        .select_related("task", "version", "task__status")
        .order_by("-created_at", "id")
    )
    serializer_class = CommentSerializer
    permission_classes = [
        permissions.IsAuthenticated,
        ActionTierPermission,
        IsAuthorOrModerator,
    ]
    filter_backends = [DjangoFilterBackend, OrderingFilter, AccessScopeFilterBackend]
    filterset_fields = ["task", "version"]
    ordering_fields = ["created_at"]
    client_project_lookup_paths = [  # noqa: RUF012
        "task__cut_unit__project",
        "task__asset_variation__head__project",
    ]
    client_extra_filter = {  # noqa: RUF012
        "is_client_visible": True,
        "task__status__is_client_allowed": True,
    }
    action_tiers = {
        "list": "any",
        "retrieve": "any",
        "create": "any",
        "update": "any",
        "destroy": "staff",
        "reply": "staff",  # this should be flipped once reply feature is added
    }

    def perform_create(self, serializer):
        if self.request.user.is_client:
            serializer.save(author=self.request.user, is_client_visible=True)
        else:
            serializer.save(author=self.request.user)

    @action(detail=True, methods=["post"])
    def reply(self, request, pk=None):
        parent = self.get_object()
        thread_root = parent.thread or parent
        reply_comment = Comment.objects.create(
            task=parent.task,
            version=parent.version,
            text=request.data.get("text", ""),
            author=request.user,
            parent=parent,
            thread=thread_root,
        )
        return Response(
            CommentSerializer(reply_comment).data, status=status.HTTP_201_CREATED
        )


class CheckListViewSet(viewsets.ModelViewSet):
    queryset = CheckList.objects.all().order_by("-created_at", "id")
    serializer_class = ChecklistSerializer
    permission_classes = [permissions.IsAuthenticated, ActionTierPermission]
    filter_backends = [DjangoFilterBackend, AccessScopeFilterBackend]
    filterset_fields = ["task"]
    action_tiers = {
        "list": "any",
        "retrieve": "any",
        "create": "any",
        "update": "any",
        "destroy": "any",
    }
    client_project_lookup_paths = [  # noqa: RUF012
        "task__cut_unit__project",
        "task__asset_variation__head__project",
    ]
    client_extra_filter = {  # noqa: RUF012
        "task__status__is_client_allowed": True,
    }
