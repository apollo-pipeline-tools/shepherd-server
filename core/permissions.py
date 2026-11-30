from rest_framework import exceptions, permissions

from core.capabilities import CAPABILITIES, implied_by

CAP_PREFIX = "cap:"

TIER_CHECKS = {
    "any": lambda u: True,
    "staff": lambda u: not u.is_client,
    "supervisor": lambda u: u.is_supervisor,
    "admin": lambda u: u.is_admin,
}


def is_valid_tier(tier):
    if tier in TIER_CHECKS:
        return True
    return tier.startswith(CAP_PREFIX) and tier[len(CAP_PREFIX) :] in CAPABILITIES


def has_tier(user, tier):
    """
    True if `user` satisfies `tier`. "cap:<name>": clients never; supervisors
    (admin implies it) always; anyone else only if their role lists <name>.
    An unknown tier or capability name denies.
    """
    if tier in TIER_CHECKS:
        return TIER_CHECKS[tier](user)
    if not is_valid_tier(tier):
        return False
    if getattr(user, "is_client", False):
        return False
    name = tier[len(CAP_PREFIX) :]
    if getattr(user, "is_admin", False):
        return True
    if implied_by(name) == "supervisor" and getattr(user, "is_supervisor", False):
        return True
    role = getattr(user, "role", None)
    return name in (getattr(role, "capabilities", None) or [])


def require_tier(user, tier):
    """For inline checks inside an action: same rule as the action_tiers entry."""
    if not has_tier(user, tier):
        raise exceptions.PermissionDenied()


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
            return not user.is_client  # clients are denied and staff pass

        action = getattr(view, "action", None)
        if action is None:  # e.g. OPTIONS / unmapped method
            return not user.is_client

        if action == "partial_update" and action not in tiers:
            action = "update"

        tier = tiers.get(action, "admin")
        return has_tier(user, tier)
