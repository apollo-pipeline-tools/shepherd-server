"""
Every routed viewset action must have an explicit tier in `action_tiers`.

ActionTierPermission defaults an unlisted action to admin-only (and a viewset
with no `action_tiers` to staff-only). That is safe, but silent, so a forgotten
tier would just look like "403 for everyone but admins". This test makes the
omission loud, naming the viewset and action.
"""

import pytest
from django.urls import URLPattern, URLResolver, get_resolver

from core.permissions import ActionTierPermission, is_valid_tier

# Views that deliberately do not use ActionTierPermission. test_opt_out_views_...
# below checks they really don't, so an entry here can't hide a view that falls
# back to the default permission classes.
OPT_OUT = {
    "CustomTokenObtainPairView",  # login: unauthenticated by definition (SimpleJWT sets permission_classes = ())
    "CustomTokenRefreshView",  # token refresh: same
    "HandoffExchangeView",  # unauthenticated: the one-time code is the credential
    "APIRootView",  # DRF's browsable index page from DefaultRouter
}


def _callbacks(patterns):
    for p in patterns:
        if isinstance(p, URLResolver):
            yield from _callbacks(p.url_patterns)
        elif isinstance(p, URLPattern):
            yield p.callback


def _routed_views():
    seen = {}
    for cb in _callbacks(get_resolver().url_patterns):
        cls = getattr(cb, "cls", None) or getattr(cb, "view_class", None)
        if cls is None or cls.__module__.startswith("django."):
            continue  # Django admin's own redirect views; admin has its own auth
        actions = set(getattr(cb, "actions", {}).values())
        seen.setdefault(cls, set()).update(actions)
    return seen


def test_every_routed_action_has_a_tier():
    gaps = []
    for cls, actions in _routed_views().items():
        if cls.__name__ in OPT_OUT:
            continue
        tiers = getattr(cls, "action_tiers", None)
        if tiers is None:
            gaps.append(f"{cls.__name__}: no action_tiers at all")
            continue
        for action in sorted(actions):
            # PATCH falls back to the `update` tier (see ActionTierPermission)
            lookup = "update" if action == "partial_update" and action not in tiers else action
            if lookup not in tiers:
                gaps.append(f"{cls.__name__}.{action}")
    assert not gaps, "Actions without a tier:\n  " + "\n  ".join(gaps)


def test_tiers_name_real_tiers():
    problems = []
    for cls in _routed_views():
        if cls.__name__ in OPT_OUT:
            continue
        for action, tier in (getattr(cls, "action_tiers", None) or {}).items():
            if not is_valid_tier(tier):
                problems.append(f"{cls.__name__}.{action}: unknown tier {tier!r}")
    assert not problems, "\n".join(problems)


def test_no_tier_for_an_unrouted_action():
    """A tier key with no route is dead config that would silently apply if a route appeared."""
    stale = []
    for cls, actions in _routed_views().items():
        if cls.__name__ in OPT_OUT:
            continue
        for action in getattr(cls, "action_tiers", None) or {}:
            if action not in actions:
                stale.append(f"{cls.__name__}.{action}")
    assert not stale, "Tiers for actions that are not routed:\n  " + "\n  ".join(stale)


@pytest.mark.parametrize("name", sorted(OPT_OUT - {"APIRootView"}))
def test_opt_out_views_do_not_use_the_tier_permission(name):
    cls = next(c for c in _routed_views() if c.__name__ == name)
    assert ActionTierPermission not in cls.permission_classes
