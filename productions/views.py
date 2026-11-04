from re import A

from django.shortcuts import get_object_or_404
from django_filters.rest_framework import DjangoFilterBackend
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter
from rest_framework.response import Response

from core.filters import AccessScopeFilterBackend
from core.permissions import (
    IsAdminOrReadOnly,
    IsSupervisorOrReadOnly,
    ActionTierPermission,
)
from productions.filters import VariationFilter
from productions.models import Asset, CutUnit, Project, Variation
from productions.serializers import (
    AssetSerializer,
    CutUnitSerializer,
    ProjectSerializer,
    VariationSerializer,
)
from productions.services import (
    add_person_to_team,
    add_variation_to_film,
    get_published_files_for_cutunit,
    remove_person_from_team,
)
from users.models import User
from users.serializers import UserSerializer


class ProjectViewSet(viewsets.ModelViewSet):
    queryset = (
        Project.objects.all().prefetch_related("clients").order_by("-created_at", "id")
    )
    serializer_class = ProjectSerializer
    permission_classes = [
        permissions.IsAuthenticated,
        IsAdminOrReadOnly,
        ActionTierPermission,
    ]
    filter_backends = [DjangoFilterBackend, OrderingFilter, AccessScopeFilterBackend]
    filterset_fields = ["status", "production_type"]
    ordering_fields = ["name", "start_date", "created_at"]
    client_project_lookup_paths = [""]
    action_tiers = {
        "list": "any",
        "retrieve": "any",
        "create": "admin",
        "update": "admin",
        "destroy": "admin",
        "team": "admin",
        "remove_team_member": "admin",
    }

    # def get_queryset(self):
    #     queryset = super().get_queryset()
    #     if self.request.user.is_admin:
    #         return queryset
    #     return queryset.filter(team=self.request.user)

    @action(detail=True, methods=["get", "post"])
    def team(self, request, pk=None):
        project = self.get_object()
        if request.method == "GET":
            return Response(
                UserSerializer(project.team.all(), many=True).data,
                status=status.HTTP_200_OK,
            )
        if not request.user.is_admin:
            return Response(status=status.HTTP_403_FORBIDDEN)

        user = get_object_or_404(User, pk=request.data.get("user_id"))
        add_person_to_team(project, user)
        return Response(
            UserSerializer(project.team.all(), many=True).data,
            status=status.HTTP_200_OK,
        )

    @action(detail=True, methods=["delete"], url_path="team/(?P<user_id>[^/.]+)")
    def remove_team_member(self, request, pk=None, user_id=None):
        if not request.user.is_admin:
            return Response(status=status.HTTP_403_FORBIDDEN)
        project = self.get_object()
        user = get_object_or_404(User, pk=user_id)
        remove_person_from_team(project, user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CutUnitViewSet(viewsets.ModelViewSet):
    queryset = (
        CutUnit.objects.all()
        .select_related("project")
        .prefetch_related("project")
        .order_by("-created_at", "id")
    )
    serializer_class = CutUnitSerializer
    permission_classes = [
        permissions.IsAuthenticated,
        IsSupervisorOrReadOnly,
        ActionTierPermission,
    ]
    filter_backends = [DjangoFilterBackend, OrderingFilter, AccessScopeFilterBackend]
    filterset_fields = ["project", "type", "parent"]
    ordering_fields = ["name", "start_frame", "created_at"]
    client_project_lookup_paths = ["project"]
    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "supervisor",
        "update": "supervisor",
        "destroy": "supervisor",
    }

    def update(self, request, *args, **kwargs):
        instance = self.get_object()
        new_name = request.data.get("name")
        if new_name and new_name != instance.name:
            affected = get_published_files_for_cutunit(instance)
            if affected.exists() and not request.data.get("confirm_rename"):
                return Response(
                    {
                        "detail": "This cut unit has published files. Confirm rename to proceed.",
                        "affected_files": [str(f.id) for f in affected],
                    },
                    status=status.HTTP_409_CONFLICT,
                )
        return super().update(request, *args, **kwargs)


class AssetViewSet(viewsets.ModelViewSet):
    queryset = (
        Asset.objects.all()
        .select_related("project")
        .prefetch_related("project__clients")
        .order_by("-created_at", "id")
    )
    serializer_class = AssetSerializer
    permission_classes = [
        permissions.IsAuthenticated,
        IsSupervisorOrReadOnly,
        ActionTierPermission,
    ]
    filter_backends = [DjangoFilterBackend, OrderingFilter, AccessScopeFilterBackend]
    filterset_fields = ["project", "type"]
    ordering_fields = ["name", "created_at"]
    client_project_lookup_paths = ["project"]
    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "supervisor",
        "update": "supervisor",
        "destroy": "supervisor",
    }


class VariationViewSet(viewsets.ModelViewSet):
    queryset = (
        Variation.objects.all()
        .select_related("head", "head__project")
        .prefetch_related("head__project__clients")
        .order_by("-created_at", "id")
    )
    serializer_class = VariationSerializer
    permission_classes = [
        permissions.IsAuthenticated,
        IsSupervisorOrReadOnly,
        ActionTierPermission,
    ]
    filter_backends = [DjangoFilterBackend, OrderingFilter, AccessScopeFilterBackend]
    filterset_class = VariationFilter
    ordering_fields = ["number", "created_at"]
    client_project_lookup_paths = ["head__project"]
    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "supervisor",
        "update": "supervisor",
        "destroy": "supervisor",
        "films": "staff",
    }

    @action(detail=True, methods=["get", "post"])
    def films(self, request, pk=None):
        variation = self.get_object()
        if request.method == "GET":
            return Response(CutUnitSerializer(variation.cuts.all(), many=True).data)
        if not request.user.is_supervisor:
            return Response(status=status.HTTP_403_FORBIDDEN)

        cut_unit = get_object_or_404(
            scope_queryset(request, Version.objects.all(), CutUnitViewSet),
            pk=request.data.get("cut_unit_id"),
        )
        add_variation_to_film(variation, cut_unit)
        return Response(
            CutUnitSerializer(variation.cuts.all(), many=True).data,
            status=status.HTTP_201_CREATED,
        )
