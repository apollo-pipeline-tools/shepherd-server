"""Pure functions: no Django, no database. Rules + context in, strings out."""

import re
from dataclasses import dataclass

from .errors import NamingError
from .rules import TOKEN, NamingRules

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")
_SEPS_RUN = re.compile(r"[_.-]{2,}")


@dataclass(frozen=True)
class NamingContext:
    kind: str  # entity kind: lib / ep / seq / cut
    role: str  # file role: wip / publish / ...
    root_dir: str  # project root the address is relative to
    project: dict
    entity: dict
    task: dict
    file: dict
    ext: str = ""


def clean_value(value, case="keep"):
    """Make one token value safe to use as part of a file or folder name."""
    s = "" if value is None else str(value).strip()
    s = _UNSAFE.sub("-", s)
    s = re.sub(r"-{2,}", "-", s).strip("-._")
    return {"lower": s.lower(), "upper": s.upper()}.get(case, s)


def render_element(element, tokens, case, where=""):
    """Fill {tokens}. An empty optional {token?} renders as "".

    The element is dropped (None) only if it contains at least one token and
    none of them produced a value. Pure literals are always kept. An empty
    required token raises NamingError. If an optional token was empty but the
    element is kept, leading/trailing [_.-] are stripped and runs of them
    collapse to the first char; otherwise the element is returned untouched.
    """
    seen = produced = empty_optional = 0

    def fill(m):
        nonlocal seen, produced, empty_optional
        name, optional = m.group(1), bool(m.group(2))
        seen += 1
        value = clean_value(tokens.get(name), case)
        if not value:
            if optional:
                empty_optional += 1
                return ""
            raise NamingError(
                f"Token {{{name}}} is empty{' for ' + where if where else ''}; "
                f"mark it optional as {{{name}?}} if that is allowed"
            )
        produced += 1
        return value

    out = TOKEN.sub(fill, element)
    if seen and not produced:
        return None
    if empty_optional:  # tidy separators left behind by the empty optional token(s)
        out = _SEPS_RUN.sub(lambda m: m.group(0)[0], out).strip("_.-")
    return out


def _render_all(elements, tokens, case, where):
    return [p for p in (render_element(e, tokens, case, where) for e in elements) if p]


def generate_name(rules: NamingRules, ctx: NamingContext) -> str:
    """Filename for one file: project + entity + task + role extras, plus extension."""
    if ctx.kind not in rules.name_entity:
        raise NamingError(f"No naming rule for entity kind {ctx.kind!r}")
    c = rules.case
    parts = (
        _render_all(rules.name_project, ctx.project, c, "project")
        + _render_all(
            rules.name_entity[ctx.kind], ctx.entity, c, f"entity '{ctx.kind}'"
        )
        + _render_all(rules.name_task, ctx.task, c, "task")
        + _render_all(
            rules.name_file.get(ctx.role, ()), ctx.file, c, f"role '{ctx.role}'"
        )
    )
    if not parts:
        raise NamingError("Naming rules produced an empty filename")
    name = rules.separator.join(parts)
    ext = clean_value(ctx.ext, "lower").lstrip(".")
    return f"{name}.{ext}" if ext else name


def generate_address(rules: NamingRules, ctx: NamingContext) -> str:
    """Folder path (relative, '/'-separated) the file lives in, under the project root."""
    if ctx.kind not in rules.struct_entity:
        raise NamingError(f"No folder rule for entity kind {ctx.kind!r}")
    if ctx.role not in rules.struct_role:
        raise NamingError(f"No folder rule for role {ctx.role!r}")
    c, ent = rules.case, rules.struct_entity[ctx.kind]
    segments = (
        _render_all(rules.struct_project, ctx.project, c, "project folder")
        + _render_all(ent.prefix, ctx.entity, c, f"entity '{ctx.kind}' prefix")
        + _render_all(ent.main, ctx.entity, c, f"entity '{ctx.kind}' folder")
        + _render_all(ent.suffix, ctx.entity, c, f"entity '{ctx.kind}' suffix")
        + _render_all(rules.struct_task, ctx.task, c, "task folder")
    )
    for seg in rules.struct_role[ctx.role].split("/"):
        rendered = render_element(seg, ctx.file, c, f"role '{ctx.role}' folder")
        if rendered:
            segments.append(rendered)
    return "/".join(segments)
