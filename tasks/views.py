from django.shortcuts import get_object_or_404
from django.core.exceptions import ValidationError
from rest_framework import viewsets, mixins, permissions, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import PermissionDenied
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework.filters import OrderingFilter

from core.permissions import IsAdminOrReadOnly
from core.mixins import idempotent
from users.models import User
from tasks.models import (
    PriorityLevel,
    TaskType,
    TaskStatus,
    Task,
    Version,
    Commit,
    Comment,
    CheckList,
)
from tasks.serializers import (
    PriorityLevelSerializer,
    TaskTypeSerializer,
    TaskStatusSerializer,
    TaskSerializer,
    VersionSerializer,
    CommitSerializer,
    CommentSerializer,
    ChecklistSerializer,
)
from tasks.services import (
    assign_task,
    reserve_version,
    create_commit,
    finalize_publish,
    subscribe_multiple_users,
    subscribe_single_user,
    unassign_task,
    unsubscribe_multiple_users,
)
from core.services import generate_path


class PriorityLevelViewSet(viewsets.ModelViewSet):
    queryset = PriorityLevel.objects.all()
    serializer_class = PriorityLevelSerializer
    permission_classes = [permissions.IsAuthenticated, IsAdminOrReadOnly]


class TaskTypeViewSet(viewsets.ModelViewSet):
    queryset = TaskType.objects.all()
    serializer_class = TaskTypeSerializer
    permission_classes = [permissions.IsAuthenticated, IsAdminOrReadOnly]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["department", "type"]


class TaskStatusViewSet(viewsets.ModelViewSet):
    queryset = TaskStatus.objects.all()
    serializer_class = TaskStatusSerializer
    permission_classes = [permissions.IsAuthenticated, IsAdminOrReadOnly]


class TaskViewSet(viewsets.ModelViewSet):
    queryset = Task.objects.all()
    serializer_class = TaskSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ["cut_unit", "asset_variation", "status", "assignee"]
    ordering_fields = ["start_date", "end_date", "created_at"]

    @action(detail=True, methods=["post"])
    def assign(self, request, pk=None):
        task = self.get_object()
        add_ids = request.data.get("add", [])
        remove_ids = request.data.get("remove", [])
        if add_ids:
            assign_task(task, user_ids=add_ids)
        if remove_ids:
            unassign_task(task, user_ids=add_ids)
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
        version = get_object_or_404(
            Version, pk=request.data.get("version_id"), task=task
        )
        try:
            result = generate_path(
                version=version,
                role=request.data.get("role"),
                file_type=request.data.get("file_type"),
                export_name=request.data.get("export_name"),
            )
        except ValidationError as e:
            return Response({"detail": str(e)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(result)

    @action(detail=True, methods=["post"])
    @idempotent
    def publish(self, request, pk=None):
        task = self.get_object()
        version = get_object_or_404(
            Version, pk=request.data.get("version_id"), task=task
        )
        try:
            version = finalize_publish(version, request.data.get("file_ids", []))
        except ValidationError as e:
            return Response({"detail": str(e)}, status=status.HTTP_409_CONFLICT)
        return Response(VersionSerializer(version).data)


class VersionViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    queryset = Version.objects.all()
    serializer_class = VersionSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ["task"]
    ordering_fields = ["version", "created_at"]

    @idempotent
    def create(self, request, *args, **kwargs):
        task = get_object_or_404(Task, pk=request.data.get("task"))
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
    queryset = Commit.objects.all()
    serializer_class = CommitSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ["task"]
    ordering_fields = ["number", "created_at"]

    def create(self, request, *args, **kwargs):
        task = get_object_or_404(Task, pk=request.data.get("task"))
        commit = create_commit(
            task=task,
            person=request.user,
            message=request.data.get("message", ""),
            metadata=request.data.get("metadata", {}),
        )
        return Response(CommitSerializer(commit).data, status=status.HTTP_201_CREATED)


class CommentViewSet(viewsets.ModelViewSet):
    queryset = Comment.objects.all()
    serializer_class = CommentSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend, OrderingFilter]
    filterset_fields = ["task", "version"]
    ordering_fields = ["created_at"]

    def perform_create(self, serializer):
        serializer.save(author=self.request.user)

    def perform_update(self, serializer):
        if serializer.instance.author_id != self.request.user.id:
            raise PermissionDenied("You can only edit your own comments.")
        serializer.save()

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
    queryset = CheckList.objects.all()
    serializer_class = ChecklistSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["task"]
