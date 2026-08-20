from rest_framework import mixins, permissions, viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView

from users.models import User, JWTToken
from users.serializers import (
    UserSerializer,
    UserAdminUpdateSerializer,
    UserSelfUpdateSerializer,
)
from users.services import revoke_all_sessions


class LogoutView(viewsets.ViewSet):
    """Revokes a single refresh token on one device"""

    def create(self, request):
        refresh_token = request.data.get("refresh")
        if not refresh_token:
            return Response(
                {"detail": "refresh token is required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        updated = JWTToken.objects.filter(
            user=request.user, refresh_token=refresh_token, is_active=True
        ).update(is_active=False)
        if not updated:
            return Response(
                {"detail": "Token not found or already inactive."},
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(status=status.HTTP_204_NO_CONTENT)


class IsSelfOrManager(permissions.BasePermission):
    def has_permission(self, request, view):
        if view.action == "create":
            return bool(request.user and request.user.has_extended_access())
        return True

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        return obj.id == request.user.id or request.user.has_extended_access()


class UserViewSet(
    mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet
):
    """
    For read-only users. User creation and management goes through admin site or a separate studio-invite flow.
    """

    queryset = User.objects.all()
    serializer_class = UserSerializer

    @action(detail=False, methods=["get"])
    def me(self, request):
        serializer = self.get_serializer(request.user)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def deactivate(self, request, pk=None):
        if not request.user.has_extended_access():
            return Response(status=status.HTTP_403_FORBIDDEN)
        target = self.get_object()
        revoke_all_sessions(target)
        JWTToken.objects.filter(user=target, is_active=True).update(is_active=False)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"])
    def set_password(self, request, pk=None):
        """
        Admin-initiated reset -- not a self-service change-my-password flow,
        which would need current-password confirmation and is a separate
        feature to build later.
        """
        if not request.user.has_extended_access():
            return Response(status=status.HTTP_403_FORBIDDEN)

        password = request.data.get("password")
        if not password:
            return Response(
                {"detail": "password is required."}, status=status.HTTP_400_BAD_REQUEST
            )

        target = self.get_object()
        target.set_password(password)
        target.save(update_fields=["password"])
        revoke_all_sessions(target)
        return Response(status=status.HTTP_204_NO_CONTENT)
