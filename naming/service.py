import os
from dataclasses import dataclass

from .context import build_context
from .errors import NamingError
from .provider import get_naming_rules
from .render import generate_address, generate_name


def safe_join(root, *parts):
    """Join and guarantee the result stays inside root (no .., no absolute parts)."""
    root = os.path.normpath(root)
    full = os.path.normpath(os.path.join(root, *parts))
    if os.path.commonpath([root, full]) != root:
        raise NamingError(f"Resolved path escapes the project root: {full!r}")
    return full


@dataclass(frozen=True)
class ResolvedPath:
    directory: str  # relative to root_dir, '/'-separated
    filename: str
    path: str  # relative to root_dir, '/'-separated; what File.path stores
    root_dir: str

    def absolute_path(self) -> str:
        return safe_join(self.root_dir, self.path)


def resolve_path(
    task,
    *,
    role,
    file_type="",
    ext="",
    version_number=None,
    suffix="",
    export_name="",
    rules=None,
) -> ResolvedPath:
    """Single entry point for the rest of the app (generate_path calls this)."""
    rules = rules or get_naming_rules()
    ctx = build_context(
        rules,
        task,
        role=role,
        version_number=version_number,
        file_type=file_type,
        ext=ext,
        suffix=suffix,
        export_name=export_name,
    )
    directory = generate_address(rules, ctx)
    filename = generate_name(rules, ctx)
    path = f"{directory}/{filename}" if directory else filename
    safe_join(ctx.root_dir, path)  # raises if the result escapes root_dir
    return ResolvedPath(
        directory=directory, filename=filename, path=path, root_dir=ctx.root_dir
    )
