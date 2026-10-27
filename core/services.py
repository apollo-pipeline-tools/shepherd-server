from django.core.exceptions import ValidationError
from django.utils.module_loading import import_string

from core.filters import AccessScopeFilterBackend


def scope_queryset(request, queryset, viewset):
    """Apply a viewset's project scoping to an arbitrary queryset.

    viewset may be the class or its dotted path (avoids serializer -> views import cycles).
    """
    if isinstance(viewset, str):
        viewset = import_string(viewset)
    return AccessScopeFilterBackend().filter_queryset(request, queryset, viewset)
