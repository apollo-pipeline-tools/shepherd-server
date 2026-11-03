import copy
import json
import pathlib
from types import SimpleNamespace as NS

import pytest

from naming import NamingError, resolve_path
from naming.preview import preview
from naming.provider import clear_naming_rules_cache, get_naming_rules
from naming.render import clean_value, render_element
from naming.rules import ROLES, ENTITY_KINDS, parse_rules
from naming.service import ResolvedPath, safe_join

RULES_FILE = (
    pathlib.Path(__file__).resolve().parents[2] / "preferences" / "naming_rules.json"
)


@pytest.fixture
def data():
    return json.loads(RULES_FILE.read_text())


@pytest.fixture
def rules(data):
    return parse_rules(data)


def make_tasks(project_name="Demo Project", root="/data/projects/demo"):
    project = NS(code="PRJ", name=project_name, root_dir=root)
    cu = lambda type, name, parent=None: NS(
        type=type, name=name, parent=parent, project=project
    )
    ep = cu("episode", "ep01")
    seq = cu("sequence", "sq010", ep)
    shot = cu("shot", "sh0100", seq)
    shot_in_ep = cu("shot", "sh0200", ep)
    asset = NS(name="bush", sequence=1, project=project)
    var = NS(head=asset, name="main", variation="var001", short_asset_type="chr")
    tt = NS(short_name="anm")
    task = lambda **kw: NS(
        type=tt,
        cut_unit=kw.get("cut_unit"),
        asset_variation=kw.get("asset_variation"),
    )
    return {
        "ep": task(cut_unit=ep),
        "seq": task(cut_unit=seq),
        "cut": task(cut_unit=shot),
        "cut_in_ep": task(cut_unit=shot_in_ep),
        "lib": task(asset_variation=var),
        "_project": project,
        "_asset": asset,
        "_var": var,
        "_cu": cu,
        "_task": task,
    }


@pytest.fixture
def tasks():
    return make_tasks()


def asset_task(tasks, sequence, name="bush"):
    asset = NS(name=name, sequence=sequence, project=tasks["_project"])
    var = NS(head=asset, name="main", variation="var001", short_asset_type="chr")
    return tasks["_task"](asset_variation=var)


PUB = dict(role="publish", ext="ma", version_number=3)


# ---------------- default file ----------------


def test_default_rules_file_is_valid(rules):
    assert rules.separator == "_"
    assert rules.case == "lower"


def test_roles_match_file_model():
    assert ROLES == ("wip", "preview", "export", "resource", "publish", "master")


def test_default_rules_render_every_kind_and_role(rules):
    lines = preview(rules)
    assert not [l for l in lines if "ERROR" in l], lines
    for kind_label in ("ep ", "seq ", "cut (in seq)", "cut (in ep)", "lib bush (1)"):
        assert sum(l.startswith(kind_label) for l in lines) == len(ROLES)
    assert len(lines) == 6 * len(ROLES)


def test_every_kind_x_role_resolves(rules, tasks):
    export = dict(export_name="camera", suffix="x")
    for key in ("ep", "seq", "cut", "lib"):
        for role in ROLES:
            r = resolve_path(
                tasks[key], role=role, ext="ma", version_number=1, rules=rules, **export
            )
            assert r.path.endswith(r.filename)


# ---------------- generation / layout ----------------


def test_relative_path_result(rules, tasks):
    r = resolve_path(tasks["cut"], rules=rules, **PUB)
    assert r.directory == "film/ep01/sq010/sh0100/anm/pub/v003"
    assert r.filename == "prj_ep01_sq010_sh0100_anm_pub_v003.ma"
    assert r.path == r.directory + "/" + r.filename
    assert not r.path.startswith("/")
    assert r.root_dir == "/data/projects/demo"
    assert r.absolute_path() == "/data/projects/demo/" + r.path


def test_layout_episode_sequence_shot(rules, tasks):
    d = lambda k: resolve_path(tasks[k], role="wip", ext="ma", version_number=1, rules=rules).directory
    assert d("ep") == "film/ep01/_episode/anm/wip"
    assert d("seq") == "film/ep01/sq010/_sequence/anm/wip"
    assert d("cut") == "film/ep01/sq010/sh0100/anm/wip"


def test_shot_directly_under_episode_drops_sequence(rules, tasks):
    r = resolve_path(tasks["cut_in_ep"], role="wip", ext="ma", version_number=1, rules=rules)
    assert r.directory == "film/ep01/sh0200/anm/wip"
    assert "ep01/ep01" not in r.directory
    assert r.filename == "prj_ep01_sh0200_anm_wip_v001.ma"


def test_no_episode_drops_the_level(rules, tasks):
    shot = tasks["_cu"]("shot", "sh0300")  # no parent at all
    t = tasks["_task"](cut_unit=shot)
    r = resolve_path(t, role="wip", ext="ma", version_number=1, rules=rules)
    assert r.directory == "film/sh0300/anm/wip"
    assert r.filename == "prj_sh0300_anm_wip_v001.ma"


def test_bush_sequence_numbering(rules, tasks):
    one = resolve_path(asset_task(tasks, 1), rules=rules, **PUB)
    two = resolve_path(asset_task(tasks, 2), rules=rules, **PUB)
    zero = resolve_path(asset_task(tasks, 0), rules=rules, **PUB)
    for r in (one, zero):
        assert "/bush/" in "/" + r.directory
        assert "bush01" not in r.path and "bush00" not in r.path
        assert r.filename.startswith("prj_bush_var001_")
    assert "/bush02/" in "/" + two.directory
    assert two.filename.startswith("prj_bush02_var001_")


def test_asset_variations_do_not_collide(rules, tasks):
    a = resolve_path(tasks["lib"], rules=rules, **PUB)
    other = NS(head=tasks["_asset"], name="damaged", variation="var002", short_asset_type="chr")
    b = resolve_path(tasks["_task"](asset_variation=other), rules=rules, **PUB)
    assert a.path != b.path
    assert a.directory == "library/build/chr/bush/var001/anm/pub/v003"


def test_is_deterministic(rules, tasks):
    assert resolve_path(tasks["cut"], rules=rules, **PUB) == resolve_path(
        tasks["cut"], rules=rules, **PUB
    )


def test_wip_and_publish_same_number_differ(rules, tasks):
    wip = resolve_path(tasks["cut"], role="wip", ext="ma", version_number=3, rules=rules)
    pub = resolve_path(tasks["cut"], rules=rules, **PUB)
    assert wip.directory != pub.directory
    assert wip.filename != pub.filename
    assert wip.filename == "prj_ep01_sq010_sh0100_anm_wip_v003.ma"
    assert pub.filename == "prj_ep01_sq010_sh0100_anm_pub_v003.ma"


def test_master_has_no_version(rules, tasks):
    r = resolve_path(tasks["cut"], role="master", ext="ma", rules=rules)
    assert r.directory.endswith("/anm/pub/master")
    assert r.filename == "prj_ep01_sq010_sh0100_anm_master.ma"


def test_suffix_present_and_absent(rules, tasks):
    without = resolve_path(tasks["cut"], rules=rules, **PUB)
    with_ = resolve_path(tasks["cut"], suffix="diffuse", rules=rules, **PUB)
    assert without.filename.endswith("_v003.ma")
    assert with_.filename == "prj_ep01_sq010_sh0100_anm_pub_v003_diffuse.ma"


def test_export_name_in_folder_and_filename(rules, tasks):
    r = resolve_path(
        tasks["cut"], role="export", ext="abc", version_number=2, export_name="camera", rules=rules
    )
    # exports are version-free: no version in the folder or the file name
    assert r.directory == "film/ep01/sq010/sh0100/anm/pub/export/camera"
    assert r.filename == "prj_ep01_sq010_sh0100_anm_camera.abc"


def test_export_without_export_name_is_an_error(rules, tasks):
    with pytest.raises(NamingError, match=r"\{export_name\} is empty"):
        resolve_path(tasks["cut"], role="export", ext="abc", version_number=2, rules=rules)


# ---------------- optional-token rule ----------------


@pytest.mark.parametrize(
    "element,expected",
    [
        ("{name}{asset_number?}", "bush"),
        ("{episode?}", None),
        ("ep{episode?}", None),
        ("master", "master"),
    ],
)
def test_render_element_optional_rule(element, expected):
    assert render_element(element, {"name": "bush", "asset_number": "", "episode": ""}, "lower") == expected


def test_render_element_required_empty_raises():
    with pytest.raises(NamingError, match=r"\{name\} is empty"):
        render_element("{name}", {"name": ""}, "lower")


@pytest.mark.parametrize(
    "element,tokens,expected",
    [
        ("{name}_{sequence?}", {"name": "cut020", "sequence": ""}, "cut020"),
        ("{a?}_{b}", {"a": "", "b": "b"}, "b"),
        ("{a}_{b?}_{c}", {"a": "a", "b": "", "c": "c"}, "a_c"),
        ("{a}_{b?}", {"a": "a", "b": "x"}, "a_x"),
        ("_episode", {}, "_episode"),
    ],
)
def test_separators_tidied_only_around_empty_optionals(element, tokens, expected):
    assert render_element(element, tokens, "lower") == expected


def test_no_trailing_separator_for_cut020(data, tasks):
    data["structure"]["entity"]["cut"]["main"] = ["{name}_{sequence?}"]
    r = parse_rules(data)
    t = tasks["_task"](cut_unit=tasks["_cu"]("shot", "cut020"))
    out = resolve_path(t, role="wip", ext="ma", version_number=1, rules=r)
    assert out.directory == "film/cut020/anm/wip"


def test_resource_requires_suffix(rules, tasks):
    with pytest.raises(NamingError, match=r"\{suffix\} is empty"):
        resolve_path(tasks["cut"], role="resource", ext="png", rules=rules)
    r = resolve_path(tasks["cut"], role="resource", ext="png", suffix="ref", rules=rules)
    assert r.directory.endswith("/anm/res")
    assert r.filename == "prj_ep01_sq010_sh0100_anm_ref.png"


# ---------------- context errors ----------------


def test_unknown_cut_unit_type_is_rejected(rules, tasks):
    t = tasks["_task"](cut_unit=tasks["_cu"]("scene", "x"))
    with pytest.raises(NamingError, match="Unknown cut unit type"):
        resolve_path(t, rules=rules, **PUB)


def test_parent_cycle_is_rejected_not_a_hang(rules, tasks):
    a = tasks["_cu"]("shot", "a")
    b = tasks["_cu"]("sequence", "b", a)
    a.parent = b
    with pytest.raises(NamingError, match="Cycle"):
        resolve_path(tasks["_task"](cut_unit=a), rules=rules, **PUB)


def test_cycle_detected_by_pk_across_instances(rules, tasks):
    """Real FK access returns a new instance per hop; the same pk must still be caught."""
    a1 = tasks["_cu"]("shot", "a")
    b = tasks["_cu"]("sequence", "b", a1)
    a2 = tasks["_cu"]("shot", "a", b)
    a1.pk = a2.pk = 1
    b.pk = 2
    a1.parent = b
    b.parent = a2
    with pytest.raises(NamingError, match="Cycle"):
        resolve_path(tasks["_task"](cut_unit=a1), rules=rules, **PUB)


def test_too_deep_hierarchy_is_rejected(rules, tasks):
    node = None
    for i in range(15):
        node = tasks["_cu"]("sequence", f"s{i}", node)
    with pytest.raises(NamingError, match="deeper"):
        resolve_path(tasks["_task"](cut_unit=node), rules=rules, **PUB)


def test_required_token_empty_is_a_clear_error(rules, tasks):
    with pytest.raises(NamingError, match=r"\{version\} is empty"):
        resolve_path(tasks["cut"], role="publish", ext="ma", rules=rules)


def test_empty_required_entity_token_names_the_token(data, tasks):
    data["naming"]["entity"]["cut"] = ["{episode}", "{name}"]
    r = parse_rules(data)
    t = tasks["_task"](cut_unit=tasks["_cu"]("shot", "sh1"))
    with pytest.raises(NamingError, match=r"\{episode\} is empty"):
        resolve_path(t, rules=r, **PUB)


def test_case_option_keep(data, tasks):
    data["case"] = "keep"
    r = parse_rules(data)
    tasks["cut"].cut_unit.name = "SH0100"
    out = resolve_path(tasks["cut"], rules=r, **PUB)
    assert "SH0100" in out.filename


def test_uppercase_values_come_out_lowercase(rules, tasks):
    tasks["cut"].cut_unit.name = "SH0100"
    tasks["cut"].cut_unit.project.code = "PRJ"
    out = resolve_path(tasks["cut"], suffix="DIFFUSE", rules=rules, **{**PUB, "ext": "MA"})
    assert out.path == out.path.lower()
    assert out.filename.endswith("_diffuse.ma")


def test_separator_and_version_format_options(data, tasks):
    data["separator"] = "-"
    data["version_format"] = "V{:02d}"
    data["case"] = "keep"
    r = parse_rules(data)
    out = resolve_path(tasks["cut"], role="publish", ext="ma", version_number=7, rules=r)
    assert out.filename == "PRJ-ep01-sq010-sh0100-anm-pub-V07.ma"
    assert out.directory.endswith("/pub/V07")


def test_task_without_entity_is_rejected(rules):
    t = NS(type=NS(short_name="anm"), cut_unit=None, asset_variation=None)
    with pytest.raises(NamingError, match="neither"):
        resolve_path(t, rules=rules, **PUB)


def test_unknown_role_is_rejected(rules, tasks):
    with pytest.raises(NamingError, match="role"):
        resolve_path(tasks["cut"], role="bogus", ext="ma", version_number=1, rules=rules)


def test_underscore_prefixed_literals_accepted(data):
    parse_rules(data)  # default file uses "_episode" / "_sequence"


# ---------------- safety ----------------


def test_hostile_values_cannot_escape_root(rules):
    t = make_tasks(project_name="../../etc/passwd")["cut"]
    t.cut_unit.name = "../../../evil name"
    r = resolve_path(t, rules=rules, **PUB)
    assert ".." not in r.path.split("/")
    assert r.absolute_path().startswith("/data/projects/demo/")


def test_suffix_cannot_escape_root(rules, tasks):
    r = resolve_path(tasks["cut"], suffix="../evil", rules=rules, **PUB)
    assert ".." not in r.path.split("/")
    assert r.filename.endswith("_evil.ma")
    assert r.absolute_path().startswith("/data/projects/demo/")


def test_export_name_cannot_escape_root(rules, tasks):
    r = resolve_path(
        tasks["cut"], role="export", ext="abc", version_number=1,
        export_name="../../x", rules=rules,
    )
    assert ".." not in r.path.split("/")


def test_absolute_path_revalidates(rules, tasks):
    r = resolve_path(tasks["cut"], rules=rules, **PUB)
    bad = ResolvedPath(r.directory, r.filename, "../../etc/passwd", r.root_dir)
    with pytest.raises(NamingError):
        bad.absolute_path()


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("Hello World", "Hello-World"),
        ("a/b\\c", "a-b-c"),
        ("..", ""),
        (".hidden", "hidden"),
        ("x  y", "x-y"),
        (None, ""),
        ("  ", ""),
        ("Ünï", "n"),
    ],
)
def test_clean_value(raw, expected):
    assert clean_value(raw) == expected


def test_safe_join_blocks_escape():
    with pytest.raises(NamingError):
        safe_join("/data/p", "..", "x")
    with pytest.raises(NamingError):
        safe_join("/data/p", "/etc/passwd")
    assert safe_join("/data/p", "a", "b.ma") == "/data/p/a/b.ma"


# ---------------- validation of the rules file ----------------


def bad(data, mutate, match):
    d = copy.deepcopy(data)
    mutate(d)
    with pytest.raises(NamingError, match=match):
        parse_rules(d)


def test_unknown_token_rejected(data):
    bad(data, lambda d: d["naming"]["task"].append("{nope}"), "not allowed here")


def test_token_from_wrong_level_rejected(data):
    bad(data, lambda d: d["naming"]["project"].append("{version}"), "not allowed here")
    bad(
        data,
        lambda d: d["naming"]["entity"]["cut"].append("{task_type}"),
        "not allowed here",
    )


def test_bare_typo_cannot_become_a_silent_folder(data):
    """The old format treated unknown words as literals; a typo became a real folder.
    Now a mistyped token is a literal only if it has no braces - and braces are validated.
    """
    bad(
        data,
        lambda d: d["structure"]["task"]["main"].__setitem__(0, "{task_typ}"),
        "not allowed here",
    )
    bad(
        data,
        lambda d: d["structure"]["task"]["main"].__setitem__(0, "{task_type"),
        "malformed",
    )


def test_path_tricks_in_literals_rejected(data):
    bad(
        data,
        lambda d: d["structure"]["entity"]["cut"]["prefix"].append(".."),
        "relative",
    )
    bad(
        data,
        lambda d: d["structure"]["entity"]["cut"]["prefix"].append("a/b"),
        "must not contain",
    )
    bad(
        data,
        lambda d: d["structure"]["entity"]["cut"]["prefix"].append("/abs"),
        "must not contain",
    )
    bad(
        data,
        lambda d: d["structure"]["role"].__setitem__("resource", "../../x"),
        "relative",
    )
    bad(
        data,
        lambda d: d["structure"]["role"].__setitem__("resource", "a//b"),
        "empty or relative",
    )
    bad(
        data,
        lambda d: d["structure"]["entity"]["cut"]["prefix"].append("sp ace"),
        "may only contain",
    )


def test_every_role_and_kind_must_be_defined(data):
    bad(data, lambda d: d["structure"]["role"].pop("master"), "missing")
    bad(data, lambda d: d["structure"]["entity"].pop("lib"), "missing")
    bad(data, lambda d: d["naming"]["entity"].pop("cut"), "missing")
    bad(
        data,
        lambda d: d["naming"]["entity"].__setitem__("dir", ["{name}"]),
        "unexpected",
    )


def test_unknown_keys_are_typos(data):
    bad(data, lambda d: d.__setitem__("seperator", "_"), "unknown key")
    bad(
        data,
        lambda d: d["structure"]["entity"]["cut"].__setitem__("sufix", []),
        "unknown key",
    )
    bad(data, lambda d: d["naming"]["file"].__setitem__("publsh", []), "unknown key")


def test_bad_options_rejected(data):
    bad(data, lambda d: d.__setitem__("separator", "/"), "separator")
    bad(data, lambda d: d.__setitem__("case", "title"), "case")
    bad(data, lambda d: d.__setitem__("version_format", "v"), "version_format")
    bad(data, lambda d: d.__setitem__("version_format", "{:q}"), "version_format")
    bad(data, lambda d: d.__setitem__("schema_version", 2), "schema_version")


def test_entity_main_folder_required(data):
    bad(
        data,
        lambda d: d["structure"]["entity"]["cut"].__setitem__("main", []),
        "must not be empty",
    )


# ---------------- provider ----------------


def test_provider_loads_and_caches(tmp_path, data):
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(data))
    clear_naming_rules_cache()
    assert get_naming_rules(p) is get_naming_rules(p)


def test_provider_reports_bad_json_and_missing_file(tmp_path):
    clear_naming_rules_cache()
    with pytest.raises(NamingError, match="Cannot read"):
        get_naming_rules(tmp_path / "missing.json")
    p = tmp_path / "bad.json"
    p.write_text("{not json")
    with pytest.raises(NamingError, match="not valid JSON"):
        get_naming_rules(p)


def test_provider_error_names_the_file(tmp_path, data):
    data["naming"]["task"] = ["{nope}"]
    p = tmp_path / "rules.json"
    p.write_text(json.dumps(data))
    clear_naming_rules_cache()
    with pytest.raises(NamingError, match="rules.json"):
        get_naming_rules(p)
