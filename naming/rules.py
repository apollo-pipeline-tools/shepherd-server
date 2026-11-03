"""Parse and validate the naming rules file.

The file is data; the *code* owns what is allowed. Admins choose order,
separators, padding and case. They cannot invent tokens, escape the project
root, or leave a role without a folder.
"""

import re
from dataclasses import dataclass

from .errors import NamingError

SCHEMA_VERSION = 1
SEPARATORS = ("_", "-", ".")
CASES = ("keep", "lower", "upper")

# Code-owned vocabulary. Add here (and in context.py) to introduce a token.
ROLES = ("wip", "preview", "export", "resource", "publish", "master")  # = File.ROLE_CHOICES
ENTITY_KINDS = ("lib", "ep", "seq", "cut")

PROJECT_TOKENS = frozenset({"code", "name"})
ENTITY_TOKENS = frozenset(
    {
        "name",
        "episode",
        "sequence",  # film side
        "short_asset_type",
        "asset_number",
        "variation",
        "variation_name",  # asset side
    }
)
TASK_TOKENS = frozenset({"task_type"})
FILE_TOKENS = frozenset({"version", "role", "file_type", "suffix", "export_name"})

TOKEN = re.compile(r"\{([a-z_]+)(\?)?\}")  # {name} required, {name?} optional
_SAFE = re.compile(r"[A-Za-z0-9._-]+")


@dataclass(frozen=True)
class EntityStructure:
    prefix: tuple
    main: tuple
    suffix: tuple


@dataclass(frozen=True)
class NamingRules:
    separator: str
    case: str
    version_format: str
    name_project: tuple
    name_entity: dict
    name_task: tuple
    name_file: dict
    struct_project: tuple
    struct_entity: dict
    struct_task: tuple
    struct_role: dict


def _check_element(element, allowed, where, *, allow_slash=False):
    if not isinstance(element, str) or not element:
        raise NamingError(f"{where}: expected a non-empty string, got {element!r}")
    for m in TOKEN.finditer(element):
        if m.group(1) not in allowed:
            raise NamingError(
                f"{where}: token {{{m.group(1)}}} is not allowed here "
                f"(allowed: {', '.join(sorted(allowed)) or 'none'}) in {element!r}"
            )
    probe = TOKEN.sub("x", element)
    if "{" in probe or "}" in probe:
        raise NamingError(f"{where}: malformed token in {element!r}")
    if "/" in probe and not allow_slash:
        raise NamingError(f"{where}: {element!r} must not contain '/'")
    for seg in (probe.split("/") if allow_slash else [probe]):
        if seg in ("", ".", ".."):
            raise NamingError(
                f"{where}: {element!r} has an empty or relative path segment"
            )
        if not _SAFE.fullmatch(seg):
            raise NamingError(
                f"{where}: {element!r} may only contain A-Z a-z 0-9 . _ - and tokens"
            )
    return element


def _elements(value, allowed, where, *, required=False):
    if not isinstance(value, list):
        raise NamingError(f"{where}: expected a list")
    if required and not value:
        raise NamingError(f"{where}: must not be empty")
    return tuple(
        _check_element(e, allowed, f"{where}[{i}]") for i, e in enumerate(value)
    )


def _dict(data, key, where):
    value = data.get(key)
    if not isinstance(value, dict):
        raise NamingError(f"{where}.{key}: missing or not an object")
    return value


def _only_keys(d, allowed, where):
    extra = set(d) - set(allowed)
    if extra:
        raise NamingError(f"{where}: unknown key(s) {sorted(extra)} (typo?)")


def _exact_keys(d, expected, where):
    missing, extra = set(expected) - set(d), set(d) - set(expected)
    if missing or extra:
        raise NamingError(
            f"{where}: missing {sorted(missing)}, unexpected {sorted(extra)}"
        )


def parse_rules(data) -> NamingRules:
    if not isinstance(data, dict):
        raise NamingError("rules: top level must be an object")
    _only_keys(
        data,
        {
            "schema_version",
            "separator",
            "case",
            "version_format",
            "naming",
            "structure",
        },
        "rules",
    )
    if data.get("schema_version") != SCHEMA_VERSION:
        raise NamingError(f"rules: schema_version must be {SCHEMA_VERSION}")

    separator = data.get("separator", "_")
    if separator not in SEPARATORS:
        raise NamingError(f"rules.separator: must be one of {SEPARATORS}")
    case = data.get("case", "keep")
    if case not in CASES:
        raise NamingError(f"rules.case: must be one of {CASES}")
    version_format = data.get("version_format", "v{:03d}")
    try:
        rendered = version_format.format(1)
    except Exception as exc:
        raise NamingError(f"rules.version_format: {exc}") from exc
    if "1" not in rendered or not _SAFE.fullmatch(rendered):
        raise NamingError(
            "rules.version_format: must format one integer, e.g. 'v{:03d}'"
        )

    naming, structure = _dict(data, "naming", "rules"), _dict(
        data, "structure", "rules"
    )
    _only_keys(naming, {"project", "entity", "task", "file"}, "naming")
    _only_keys(structure, {"project", "entity", "task", "role"}, "structure")

    # ---- naming (filename parts)
    name_entity = _dict(naming, "entity", "naming")
    _exact_keys(name_entity, ENTITY_KINDS, "naming.entity")
    name_file = _dict(naming, "file", "naming")
    _only_keys(name_file, ROLES, "naming.file")

    # ---- structure (folders)
    struct_project = _dict(structure, "project", "structure")
    _only_keys(struct_project, {"main"}, "structure.project")
    struct_entity = _dict(structure, "entity", "structure")
    _exact_keys(struct_entity, ENTITY_KINDS, "structure.entity")
    struct_task = _dict(structure, "task", "structure")
    _only_keys(struct_task, {"main"}, "structure.task")
    struct_role = _dict(structure, "role", "structure")
    _exact_keys(struct_role, ROLES, "structure.role")

    entities = {}
    for kind, spec in struct_entity.items():
        where = f"structure.entity.{kind}"
        if not isinstance(spec, dict):
            raise NamingError(f"{where}: expected an object")
        _only_keys(spec, {"prefix", "main", "suffix"}, where)
        entities[kind] = EntityStructure(
            prefix=_elements(spec.get("prefix", []), ENTITY_TOKENS, f"{where}.prefix"),
            main=_elements(
                spec.get("main"), ENTITY_TOKENS, f"{where}.main", required=True
            ),
            suffix=_elements(spec.get("suffix", []), ENTITY_TOKENS, f"{where}.suffix"),
        )

    return NamingRules(
        separator=separator,
        case=case,
        version_format=version_format,
        name_project=_elements(
            naming.get("project"), PROJECT_TOKENS, "naming.project", required=True
        ),
        name_entity={
            k: _elements(v, ENTITY_TOKENS, f"naming.entity.{k}", required=True)
            for k, v in name_entity.items()
        },
        name_task=_elements(
            naming.get("task"), TASK_TOKENS, "naming.task", required=True
        ),
        name_file={
            k: _elements(v, FILE_TOKENS, f"naming.file.{k}")
            for k, v in name_file.items()
        },
        struct_project=_elements(
            struct_project.get("main", []), PROJECT_TOKENS, "structure.project.main"
        ),
        struct_entity=entities,
        struct_task=_elements(
            struct_task.get("main", []), TASK_TOKENS, "structure.task.main"
        ),
        struct_role={
            k: _check_element(v, FILE_TOKENS, f"structure.role.{k}", allow_slash=True)
            for k, v in struct_role.items()
        },
    )
