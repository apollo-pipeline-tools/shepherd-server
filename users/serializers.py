from rest_framework import serializers
from rest_framework_simplejwt.serializers import (
    TokenObtainPairSerializer,
    TokenRefreshSerializer,
)
from rest_framework_simplejwt.tokens import RefreshToken
from django.utils import timezone
from core.capabilities import CAPABILITIES
from core.permissions import CAP_PREFIX, has_tier
from users.models import User, JWTToken


class UserSerializer(serializers.ModelSerializer):
    """Base representation. Fully read-only — what list/retrieve/me return."""

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "role",
            "departments",
            "avatar",
            "is_active",
            "last_seen",
            "site",
            "capabilities",
        ]
        read_only_fields = ["id", "is_active", "last_seen", "site", "capabilities"]

    capabilities = serializers.SerializerMethodField()

    def get_capabilities(self, user):
        """Effective capabilities (role list plus whatever the role flags imply)."""
        return [c for c in CAPABILITIES if has_tier(user, f"{CAP_PREFIX}{c}")]

    def to_representation(self, instance):
        data = super().to_representation(instance)
        # site is for the user themselves (and admins), not for colleagues
        user = getattr(self.context.get("request"), "user", None)
        if user is not None and instance.pk != user.pk and not getattr(user, "is_admin", False):
            data.pop("site", None)
            data.pop("capabilities", None)
        return data


class UserSelfUpdateSerializer(UserSerializer):
    """
    Used when the caller is editing their own record. Deliberately narrow —
    identity fields (username, email) and anything role/access-related stay
    read-only even for yourself. Email changes would need a reverification
    flow later; TODO
    """

    class Meta(UserSerializer.Meta):

        read_only_fields = [
            f
            for f in UserSerializer.Meta.fields
            if f not in ("first_name", "last_name", "avatar")
        ]


class UserAdminUpdateSerializer(UserSerializer):
    """
    Used when the caller is an admin. role, departments, site, and
    is_active become writable. is_staff is deliberately never exposed here —
    that's Django admin-site access, a different and more sensitive lever
    than application Role, and stays admin-only via the Django admin itself.
    """

    class Meta(UserSerializer.Meta):
        read_only_fields = [
            f
            for f in UserSerializer.Meta.fields
            if f
            not in (
                "role",
                "departments",
                "is_active",
                "site",
                "first_name",
                "last_name",
                "avatar",
            )
        ]


class HandoffCreateSerializer(serializers.Serializer):
    client = serializers.RegexField(r"^[a-z0-9_-]{1,32}\Z")


class HandoffExchangeSerializer(serializers.Serializer):
    code = serializers.CharField(write_only=True)


class UserCreateSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, required=False, allow_null=True)

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "email",
            "first_name",
            "last_name",
            "role",
            "departments",
            "password",
        ]
        read_only_fields = ["id"]

    def create(self, validated_data):
        password = validated_data.pop("password", None)
        departments = validated_data.pop("departments", [])
        user = User.objects.create_user(password=password, **validated_data)
        if departments:
            user.departments.set(departments)
        return user
