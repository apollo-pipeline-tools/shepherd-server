"""Where the rules come from. Today: a JSON file. Later (web-service mode):
read a DB row and feed the same parse_rules(). Callers only use get_naming_rules()."""

import json
from functools import lru_cache

from .errors import NamingError
from .rules import NamingRules, parse_rules


@lru_cache(maxsize=None)
def _load(path: str) -> NamingRules:
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except OSError as exc:
        raise NamingError(f"Cannot read naming rules file {path!r}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise NamingError(
            f"Naming rules file {path!r} is not valid JSON: {exc}"
        ) from exc
    try:
        return parse_rules(data)
    except NamingError as exc:
        raise NamingError(f"{path}: {exc}") from exc


def get_naming_rules(path=None) -> NamingRules:
    if path is None:
        from django.conf import settings

        path = getattr(settings, "NAMING_RULES_PATH", None)
        if not path:
            raise NamingError("settings.NAMING_RULES_PATH is not set")
    return _load(str(path))


def clear_naming_rules_cache():
    _load.cache_clear()
