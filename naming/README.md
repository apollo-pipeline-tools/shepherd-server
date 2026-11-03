# naming: rule-driven names and addresses

One rules file per deployment (`naming_rules.json`). Pure generators, one provider, one entry point.

    from naming import resolve_path
    r = resolve_path(task, role="publish", file_type="ma", ext="ma", version_number=3,
                     suffix="", export_name="")
    r.directory, r.filename, r.path   # all RELATIVE to the project root, '/'-separated
    r.absolute_path()                 # root_dir + path, checked to stay inside root_dir

`path` is what `File.path` stores. Pass the Commit number as `version_number` for role `wip`,
the Version number for every other role.

## Wiring (Django)
1. `naming` is a Django app (no models): add `"naming"` to `INSTALLED_APPS`.
2. Set `NAMING_RULES_PATH` (env var or settings; default `preferences/naming_rules.json`). Mount the file read-only in containers.
3. Startup validation is a system check (`naming.E001`, `naming/checks.py`), run by `manage.py check`, `runserver` and `migrate`. It reports a broken file as an error instead of raising in `ready()`.
4. `python manage.py check_naming_rules [--path FILE]` validates the file and prints sample paths.
5. Make `core.services.generate_path` a thin wrapper over `resolve_path`.
6. `NamingError` is mapped to HTTP 400 (`code: naming_error`) by `core.exceptions.exception_handler`.
7. Load tasks with `select_related("cut_unit__parent__parent", "cut_unit__project", "asset_variation__head__project", "asset_variation__head__type", "type")`.

## Rules file
- `{token}` required, `{token?}` optional. Plain text is a literal.
- Empty optional token renders as "". An element is dropped only if it has at least one token and none produced a value; pure literals are always kept. An empty required token is an error.
  `"{name}{asset_number?}"` + "" -> `bush`; `"{episode?}"` + "" -> dropped; `"ep{episode?}"` + "" -> dropped; `"master"` -> `master`.
- Roles (match `File.ROLE_CHOICES`): `wip`, `preview`, `export`, `resource`, `publish`, `master`. Every role needs a `structure.role` entry.
- File tokens: `version`, `role`, `file_type`, `suffix`, `export_name`.
- Tokens are checked per level (project / entity / task / file). Unknown or misplaced tokens fail at load.
- `structure.role` maps a file role to a sub-folder; it may contain `/` and `{version}`.
- Changing a rule only affects future files: `File.path` is stored at publish time.

## Tests
`pytest naming/tests`. `test_naming.py` is pure Python (no database); `test_django.py` covers the system check and management command.
(`-p no:django` no longer works: `pytest.ini` addopts include pytest-django flags.)
