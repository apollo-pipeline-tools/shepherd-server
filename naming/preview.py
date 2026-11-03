"""Render sample paths for every sample entity x role so an admin can eyeball a rules change."""

from types import SimpleNamespace as NS

from .errors import NamingError
from .rules import ROLES
from .service import resolve_path


def _samples():
    project = NS(code="PRJ", name="Demo Project", root_dir="/data/projects/demo")
    cu = lambda type, name, parent=None: NS(
        type=type, name=name, parent=parent, project=project
    )
    ep = cu("episode", "ep01")
    seq = cu("sequence", "sq010", ep)
    shot = cu("shot", "sh0100", seq)
    shot_in_ep = cu("shot", "sh0200", ep)  # shot parented directly to an episode

    atype = "chr"
    bush1 = NS(name="bush", sequence=1, project=project)
    bush2 = NS(name="bush", sequence=2, project=project)
    var = lambda head: NS(
        head=head, name="main", variation="var001", short_asset_type=atype
    )

    tt = NS(short_name="anm")
    mk = lambda **kw: NS(
        type=tt,
        cut_unit=kw.get("cut_unit"),
        asset_variation=kw.get("asset_variation"),
    )
    return {
        "ep": mk(cut_unit=ep),
        "seq": mk(cut_unit=seq),
        "cut (in seq)": mk(cut_unit=shot),
        "cut (in ep)": mk(cut_unit=shot_in_ep),
        "lib bush (1)": mk(asset_variation=var(bush1)),
        "lib bush (2)": mk(asset_variation=var(bush2)),
    }


def preview(rules):
    lines = []
    for label, task in _samples().items():
        for role in ROLES:
            try:
                r = resolve_path(
                    task,
                    role=role,
                    file_type="ma",
                    ext="ma",
                    version_number=3,
                    suffix="diffuse",
                    export_name="camera",
                    rules=rules,
                )
                lines.append(f"{label:13} {role:9} {r.path}")
            except NamingError as exc:
                lines.append(f"{label:13} {role:9} ERROR: {exc}")
    return lines
