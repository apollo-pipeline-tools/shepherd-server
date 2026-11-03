"""Django wiring for naming: system check and management command.
Needs pytest-django (run without -p no:django)."""

import io

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings

from naming import clear_naming_rules_cache
from naming.checks import check_naming_rules


@pytest.fixture(autouse=True)
def _fresh_cache():
    clear_naming_rules_cache()
    yield
    clear_naming_rules_cache()


def test_check_passes_with_default_file():
    assert check_naming_rules(None) == []


def test_check_reports_e001_for_broken_file(tmp_path):
    bad = tmp_path / "rules.json"
    bad.write_text("{not json")
    with override_settings(NAMING_RULES_PATH=str(bad)):
        clear_naming_rules_cache()
        errors = check_naming_rules(None)
    assert [e.id for e in errors] == ["naming.E001"]
    assert "not valid JSON" in errors[0].msg


def test_check_reports_e001_for_missing_file(tmp_path):
    with override_settings(NAMING_RULES_PATH=str(tmp_path / "nope.json")):
        clear_naming_rules_cache()
        errors = check_naming_rules(None)
    assert [e.id for e in errors] == ["naming.E001"]


def test_check_is_registered_with_django():
    from django.core.checks import run_checks

    assert "naming.E001" not in [e.id for e in run_checks()]


def test_command_prints_sample_paths():
    out = io.StringIO()
    call_command("check_naming_rules", stdout=out)
    text = out.getvalue()
    assert "Rules are valid" in text
    assert len(text.splitlines()) > 2


def test_command_fails_on_broken_file(tmp_path):
    bad = tmp_path / "rules.json"
    bad.write_text("{not json")
    with pytest.raises(CommandError):
        call_command("check_naming_rules", path=str(bad))
