"""Turn ORM objects into a NamingContext.

This is the ONLY place that knows about model attributes. Duck-typed, so it
needs no imports of the models (and no circular imports). Load the task with
select_related(
    "cut_unit__parent__parent", "cut_unit__project",
    "asset_variation__head__project", "asset_variation__head__type", "type",
)
to keep it at one query.

version_number: callers pass the Commit number for role "wip" and the Version
number for every other role. Both are formatted with rules.version_format.
"""

from .errors import NamingError
from .render import NamingContext
from .rules import NamingRules

KIND = {"episode": "ep", "sequence": "seq", "shot": "cut"}
MAX_HOPS = 10


def _ancestor_names(cut_unit):
    """Names of the first 'episode' and first 'sequence' on self + ancestors ('' if none)."""
    found = {"episode": "", "sequence": ""}
    seen = set()
    node = cut_unit
    for _ in range(MAX_HOPS + 1):
        if node is None:
            return found
        # pk, not id(): each .parent fetch can be a new instance of the same row
        key = getattr(node, "pk", None) or id(node)
        if key in seen:
            raise NamingError(f"Cycle in cut unit parents at {node.name!r}")
        seen.add(key)
        if node.type in found and not found[node.type]:
            found[node.type] = node.name
        node = node.parent
    raise NamingError(f"Cut unit hierarchy deeper than {MAX_HOPS} levels")


def build_context(
    rules: NamingRules,
    task,
    *,
    role,
    version_number=None,
    file_type="",
    ext="",
    suffix="",
    export_name="",
) -> NamingContext:
    cu = getattr(task, "cut_unit", None)
    var = getattr(task, "asset_variation", None)

    if cu is not None:  # film side
        if cu.type not in KIND:
            raise NamingError(f"Unknown cut unit type {cu.type!r}")
        kind = KIND[cu.type]
        project = cu.project
        names = _ancestor_names(cu)
        tokens = {
            "name": cu.name,
            "episode": names["episode"],
            "sequence": names["sequence"],
        }
    elif var is not None:  # asset side
        asset = var.head
        kind = "lib"
        project = asset.project
        seq = asset.sequence or 0
        tokens = {
            "name": asset.name,
            "asset_number": "" if seq <= 1 else f"{seq:02d}",
            "variation": var.variation,  # property, 'var001'
            "variation_name": var.name,
            "short_asset_type": var.short_asset_type,
        }
    else:
        raise NamingError("Task has neither a cut_unit nor an asset_variation")

    if kind not in rules.name_entity:
        raise NamingError(f"No naming rule for entity kind {kind!r}")

    return NamingContext(
        kind=kind,
        role=role,
        root_dir=project.root_dir,
        project={"code": project.code, "name": project.name},
        entity=tokens,
        task={"task_type": task.type.short_name},
        file={
            "version": (
                rules.version_format.format(version_number)
                if version_number is not None
                else ""
            ),
            "role": role,
            "file_type": file_type,
            "suffix": suffix,
            "export_name": export_name,
        },
        ext=ext,
    )
