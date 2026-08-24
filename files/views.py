from django.core.exceptions import ValidationError as DjangoValidationError
from django.shortcuts import get_object_or_404
from rest_framework import viewsets, permissions, mixins, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.exceptions import ValidationError as DRFValidationError
from django_filters.rest_framework import OrderingFilter, DjangoFilterBackend

from core.permissions import IsAdminOrReadOnly, IsSupervisorOrReadOnly
from files.models import File, FileType, LinkFile, Annotation
from files.serializers import (
    FileSerializer,
    FileTypeSerializer,
    LinkFileSerializer,
    AnnotationSerializer,
)
from files.services import upload_file

from tasks.models import Version


class FileTypeViewSet(viewsets.ModelViewSet):
    queryset = FileType.objects.all()
    serializer_class = FileTypeSerializer
    permission_classes = [permissions.IsAuthenticated, IsAdminOrReadOnly]


class FileViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    queryset = File.objects.all()
    serializer_class = FileSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["type", "role", "upload_status"]

    @action(methods=["past"], detail=False, url_path="upload")
    def upload(self, request):
        version = get_object_or_404(Version, pk=request.data.get("version_id"))
        uploaded_file = request.FILES.get("file")
        if not upload_file:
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
                export_name=request.data.geT("export_name"),
                user=request.user,
            )

        except DjangoValidationError as e:
            raise DRFValidationError(e.message if hasattr(e, "message") else str(e))

        return Response(
            self.get_serializer_class(file_obj).data, status=status.HTTP_201_CREATED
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
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["source", "target"]


class AnnotationViewSet(viewsets.ModelViewSet):
    queryset = Annotation.objects.all()
    serializer_class = AnnotationSerializer
    permission_classes = [permissions.IsAuthenticated]
    filter_backends = [DjangoFilterBackend]
    filterset_fields = ["file"]
