from django.db.models import Q
from rest_framework.filters import BaseFilterBackend


def _prefixed(path, field):
    """Empty path means the current model IS the Project -- no traversal prefix needed."""
    return field if not path else f"{path}__{field}"


class AccessScopeFilterBackend(BaseFilterBackend):
    """
    Narrows a queryset by project scope: admins see everything, clients see
    only their attached projects' client-allowed content (plus whatever
    extra condition the viewset declares), staff see anything in a project
    they're a team member of.

    A viewset opts in by declaring:
      client_project_lookup_paths = [<path to Project from this model>, ...]
      client_extra_filter = {...}   # optional, e.g. {"status__is_client_allowed": True}
    Omitting client_project_lookup_paths opts a viewset OUT of scoping
    entirely (queryset passes through untouched) -- e.g. studio-config
    viewsets like TaskType/TaskStatus that every role can read freely.
    """

    def filter_queryset(self, request, queryset, view):
        user = request.user

        if getattr(user, "is_admin", False):
            return queryset
        project_paths = getattr(view, "client_project_lookup_paths", None)
        if not project_paths:
            return queryset
        if not getattr(user, "is_authenticated", False):
            return queryset.none()
        if getattr(user, "is_client", False):
            q = Q()
            for path in project_paths:
                q |= Q(**{f"{_prefixed(path, 'clients')}": user})
            extra = getattr(view, "client_extra_filter", {})
            return queryset.filter(q, **extra).distinct()

        q = Q()
        for path in project_paths:
            q |= Q(**{f"{_prefixed(path, 'team')}": user})
        
        return queryset.filter(q).distinct()
