from rest_framework import mixins, permissions, viewsets, status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework_simplejwt.exceptions import TokenError, InvalidToken
from django.utils import timezone
from users.models import User, JWTToken
from users.serializers import (
    UserCreateSerializer,
    UserSerializer,
    UserAdminUpdateSerializer,
    UserSelfUpdateSerializer,
)
from users.services import revoke_all_sessions
from core.permissions import ActionTierPermission


class CustomTokenObtainPairView(TokenObtainPairView):
    """
    Uses the stock TokenObtainPairSerializer as-is -- it only needs to
    authenticate and issue tokens. Recording the JWTToken row is session
    bookkeeping, an orchestration step that belongs here, after validation
    has already succeeded, not inside the serializer's validate().
    """

    def post(self, request, *args, **kwargs):
        serializer = self.get_serializer(data=request.data)
        try:
            serializer.is_valid(raise_exception=True)
        except TokenError as e:
            raise InvalidToken(e.args[0])

        JWTToken.objects.create(
            user=serializer.user,
            refresh_token=serializer.validated_data["refresh"],
            os=request.META.get("HTTP_X_CLIENT_OS", ""),
            browser=request.META.get("HTTP_USER_AGENT", "")[:150],
            ip=self._client_ip(request),
            expires_time=self._refresh_expiry(serializer.validated_data["refresh"]),
        )
        return Response(serializer.validated_data, status=status.HTTP_200_OK)

    @staticmethod
    def _client_ip(request):
        xff = request.META.get("HTTP_X_FORWARDED_FOR")
        if xff:
            return xff.split(",")[0].strip()
        return request.META.get("REMOTE_ADDR")

    @staticmethod
    def _refresh_expiry(refresh_str):
        token = RefreshToken(refresh_str)
        return timezone.datetime.fromtimestamp(
            token["exp"], tz=timezone.get_current_timezone()
        )


class CustomTokenRefreshView(TokenRefreshView):
    """
    Revocation check happens here, before delegating to the stock view --
    same reasoning: "is this session revoked" is a business rule the view
    enforces, not something baked into the serializer's validate().
    """

    def post(self, request, *args, **kwargs):
        refresh_str = request.data.get("refresh")
        record = JWTToken.objects.filter(refresh_token=refresh_str).first()
        if record and not record.is_active:
            return Response(
                {"detail": "This session has been revoked."},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        return super().post(request, *args, **kwargs)


class LogoutView(viewsets.ViewSet):
    """Revokes a single refresh token on one device"""

    action_tiers = {"create": "any"}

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


class IsSelfOrAdmin(permissions.BasePermission):
    """
    Writes to a user record: admins may edit anyone, everyone else only
    themselves. Supervisors are deliberately not included -- the admin
    serializer can change role and is_active, so a supervisor editing
    users could promote themselves or lock out an admin.
    """

    def has_object_permission(self, request, view, obj):
        if request.method in permissions.SAFE_METHODS:
            return True
        return obj.id == request.user.id or request.user.is_admin


class UserViewSet(
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.UpdateModelMixin,
    viewsets.GenericViewSet,
):
    """
    For read-only users. User creation and management goes through admin site or a separate studio-invite flow.
    """

    queryset = User.objects.all()
    permission_classes = [
        permissions.IsAuthenticated,
        ActionTierPermission,
        IsSelfOrAdmin,
    ]

    action_tiers = {
        "list": "staff",
        "retrieve": "staff",
        "create": "admin",
        "update": "any",
        "destroy": "admin",
        "me": "any",
        "deactivate": "admin",
        "set_password": "admin",
    }

    def get_serializer_class(self):
        if self.action == "create":
            return UserCreateSerializer
        if self.action in ("update", "partial_update"):
            # IsSelfOrAdmin has already limited non-admins to their own record
            if self.request.user.is_admin:
                return UserAdminUpdateSerializer
            return UserSelfUpdateSerializer
        return UserSerializer

    @action(detail=False, methods=["get"])
    def me(self, request):
        serializer = self.get_serializer(request.user)
        return Response(serializer.data, status=status.HTTP_200_OK)

    @action(detail=True, methods=["post"])
    def deactivate(self, request, pk=None):
        if not request.user.is_admin:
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
        if not request.user.is_admin:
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
