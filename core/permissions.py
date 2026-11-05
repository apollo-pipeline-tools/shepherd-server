from rest_framework import permissions

TIER_CHECKS = {
    "any": lambda u: True,
    "staff": lambda u: not u.is_client,
    "supervisor": lambda u: u.is_supervisor,
    "admin": lambda u: u.is_admin,
}


class IsAdminOrReadOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return bool(request.user and request.user.is_admin)


class IsSupervisorOrReadOnly(permissions.BasePermission):
    def has_permission(self, request, view):
        if request.method in permissions.SAFE_METHODS:
            return True
        return bool(request.user and request.user.is_supervisor)


class IsAuthorOrModerator(permissions.BasePermission):
    """
    Edit is limited to the object's author; delete to the author or a supervisor.
    Used by CommentViewSet and CommitViewSet. The author field is "author" unless
    the view sets `author_field` (Commit uses "person").
    """

    def has_object_permission(self, request, view, obj):
        if view.action not in ("update", "partial_update", "destroy"):
            return True
        field = getattr(view, "author_field", "author")
        if getattr(obj, f"{field}_id") == request.user.id:
            return True
        return view.action == "destroy" and request.user.is_supervisor


class ActionTierPermission(permissions.BasePermission):
    def has_permission(self, request, view):
        user = request.user
        if not (user and user.is_authenticated):
            return False

        tiers = getattr(view, "action_tiers", None)

        if tiers is None:
            return user.is_client  # clients are denied and staff pass

        action = getattr(view, "action", None)
        if action is None:  # e.g. OPTIONS / unmapped method
            return not user.is_client

        if action == "partial_update" and action not in tiers:
            action = "update"

        tier = tiers.get(action, "admin")
        return TIER_CHECKS[tier](user)
