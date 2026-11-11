# Smoke test

A manual end-to-end check of a **live** shepherd server over HTTP. It is not part of pytest and
it writes real rows and files, so point it at a dev server only.

## One-time server setup

The API has no routes to create roles, departments or asset types, and none to attach clients to a
project, so the script needs a few rows made on the server:

    docker compose exec shepherd python manage.py seed_smoke --password smoke

`seed_smoke` refuses to run when `DEBUG` is False. It creates (and on re-run leaves alone) the roles
`admin`/`supervisor`/`staff`/`client`, the users `smoke_supervisor`, `smoke_staff`, `smoke_outsider`
and `smoke_client`, a `smoke` department, and a project `smoke-seed` with `smoke_client` attached.
You also need an admin login for `--email`/`--password` (e.g. `manage.py seed_dev` gives
`artist@dev.local` / `dev`). Login uses the **username**, so the part of `--email` before the `@`
is tried first; pass `--username` if yours differs.

## Windows

    py -3 -m venv .venv
    .venv\Scripts\activate
    pip install requests
    python tools\smoke\smoke.py --base http://SERVER:8000 --email artist@dev.local --password dev

The dev server must listen on an address you can reach (`runserver 0.0.0.0:8000`).

| Option | Meaning |
|---|---|
| `--base URL` | server root, without `/api/v1` |
| `--email`, `--password` | an admin user (`--username` if it differs from the email's local part) |
| `--smoke-password` | password given to `seed_smoke` (default `smoke`) |
| `--section N` | run one section (0-15); fixtures it needs are built quietly |
| `--step` | wait for Enter after every check |
| `-v` | print every request and response body (tokens are masked) |
| `--cleanup-cmd CMD` | how to run a command on the server (default `docker compose exec -T shepherd`; it is started in the server's repo folder, so run the script from a machine that has it) |
| `--no-cleanup` | keep everything the run created, to inspect it |
| `--share-root PATH` | where this machine sees the server's `SERVER_STORAGE_ROOT`; enables the direct-register checks in section 11 |

Exit code is 1 if any check FAILs, else 0. Every run uses a random 6-hex suffix in all names, so
runs do not collide.

## Sections

0 Auth - 1 Users - 2 Lookups (types, statuses, priorities, file types) - 3 Projects - 4 CutUnits -
5 Assets/Variations - 6 Tasks (assign, watch, checklist, generate-path) - 7 Commits/WIP -
8 Versions/Publish/master - 9 Exports (single and bundle) - 10 Resources - 11 Storage and remote
site - 12 Comments - 13 Access control - 14 Lineage/links - 15 Cleanup.

Sections after 3 work inside the `smoke-seed` project (it is where `smoke_client` is attached);
section 3 uses a throwaway project that section 15 deletes. Section 14 needs the files section 8
creates, so run it with 8 or in a full run.

## Reading the output

    [PASS] 8.finalize_with_commit - expected 200 and publish_status complete, got 200
    [FAIL] 7.second_wip_409 - expected 409 wip_exists, got 409 path_conflict :: {...}
    [SKIP] 11.direct_register - no --share-root given

- `expected` is status (plus the error `code`, plus a body assertion after "and"); `got` is what came back.
- A FAIL line ends with the start of the response body. Re-run that section with `-v` for the whole exchange.
- SKIP means a check could not run because something it needs is missing (the reason is printed).
- Checks tagged `(CLAUDE.md: ...)` assert what CLAUDE.md documents; a FAIL there means the code and
  the documented design disagree, not necessarily that the code is wrong.
- A FAIL early in a chain (project, cut unit, task) makes the later checks SKIP rather than fail.

## Cleanup

At the end of every run the script removes what it created. The API cannot do that (tasks that own
files are protected, files, types, statuses and priorities have no delete routes), so it runs a
management command on the server:

    docker compose exec -T shepherd python manage.py smoke_cleanup --suffix <hex6> [--staging-key <uuid> ...]

It deletes this run's files on disk (production copies, staging blobs, the members of bundles, then
the empty folders), then the database rows: files, tasks with their versions, commits, comments and
checklists, cut units, assets, the throwaway project, task type, statuses, priority, file types, the
temporary user, idempotency keys and this run's login sessions. The seed users, roles, department and
the `smoke-seed` project stay. Afterwards the script checks over the API that the ids are gone (404)
and, with `--share-root`, that nothing named with the suffix is left on the share.

If the script cannot start the command (no Docker on this machine) it SKIPs that check and prints the
command to run by hand. Other helpers: `--no-cleanup` keeps the data; on the server,
`manage.py smoke_cleanup --all` sweeps the leftovers of every earlier run (and empties the
`smoke-seed` folder), `--dry-run` only reports. All of it refuses to run when `DEBUG` is off.
