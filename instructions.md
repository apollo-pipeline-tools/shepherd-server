I'd write a new `shepherd_sdk` package and borrow ideas from the old one, not port it. Your summary describes a Maya plugin with a thin SDK underneath, and most of that SDK is coupled to the old contract or broken.

## Verdict

**Rewrite the SDK core, reuse a few patterns, and leave the Maya plugin for a separate step.**

- **Reusable ideas:**
  - one endpoint table (`config/endpoints.py`);
  - HTTP status mapped to typed exceptions;
  - a Maya-free core with no `maya.cmds` imports;
  - the `associated_files` dependency check.
- **Not worth porting:**
  - `file_service.py` (broken packaging, swallowed errors);
  - `file_handler.py` and the controllers;
  - the singleton-and-`os.environ` state;
  - the import-time login.
- **Not in scope:** the preview stack, scene checks and UI stay with the plugin, and the SDK shouldn't know they exist.

The old `new_name`/`new_path`/`associated_files`/`versions/publish/` endpoints don't exist on Shepherd, so the SDK's whole service layer maps to different routes. Starting from the current server contract is cheaper than patching.

## Design

**Environment constraint.** The SDK has to run inside the DCCs' bundled Pythons (roughly 3.9–3.11) and install without compiled dependencies.
- Use pure Python 3.9+.
- Make `requests` the only dependency. Drop `aiohttp`, `keyring<23`, `tinydb`, `decouple` and `urllib3<2`.
- Add no Qt or DCC imports.

**Layers.**
```
shepherd_sdk/
  client.py        ShepherdClient(base_url, ...)  explicit instance, no singleton
  http.py          requests.Session, timeouts, refresh-on-401, error parsing
  errors.py        ShepherdError + subclasses carrying .status, .code, .detail
  auth.py          login/refresh/logout, pluggable token store (memory default)
  resources/       tasks, versions, commits, files, projects, users, ...
  transfer/        upload (http), register (direct), staging, bundles, hashing
  publish.py       reserve -> transfer -> finalize, with cleanup
  storage.py       probe + platform + share detection -> choose direct/http
  paths.py         platform mapping helpers (client_path)
```

**Contract points that change the old design** (from CLAUDE.md and the routes I just checked):
- **Base path and routes:** `/api/v1/`, flat resources (`files/`, `versions/`, `commits/`, `taskstatuses/`). No `new_name`/`new_path`. Names come from `tasks/{id}/generate-path/`, and the server returns paths relative to `Project.root_dir`.
- **Auth:** `auth/token/` and `auth/token/refresh/` are SimpleJWT, and there is no `is_authenticated` endpoint. The access token lives 10 minutes in production and 7 days in debug, so refresh-on-401 is required. The old per-call auth check goes away, which removes the doubled round trips. I haven't confirmed the exact JSON keys of the custom login response, so check `users/serializers.py` before coding the parser.
- **Error shape:** DRF field errors, or `{"detail", "code"}` for coded errors such as `path_conflict`, `wip_exists`, `verification_failed` and `files_not_ready`. The SDK should raise subclasses keyed on `code`. This replaces the old "log and return None".
- **Publish flow:** reserve with `POST /versions/`, upload with `POST /files/upload/` linked to that version, then `POST tasks/{id}/publish/`. That fixes the old publish's orphan-on-failure problem, because the server already supports it. The SDK just needs to stop swallowing errors.
- **Transfer:**
  - The old plugin did both an HTTP upload and a client-side `shutil.copy2` into the share. On Shepherd, `generate-path` returns `method` as `direct` or `http`.
  - Direct means the client writes `<final>.<hex>.tmp` into the share and calls `files/register/` with size and sha256.
  - HTTP uploads to `files/upload/`.
  - Remote-site users get HTTP only.
  - The SDK should hide this behind one `client.files.send(...)` call and pick the method from `storage/?platform=` plus the probe-file check.
  - Hash while writing, as the server does.
- **Bundles and sequences:** the server has `kind=bundle` with a manifest. The old packaging path was unusable, so build bundle support new, on the register and staging routes.
- **Dedup and idempotency:** uploads dedup on (path, hash), and `Idempotency-Key` is supported. The SDK can retry safely on timeouts, which it couldn't before.
- **Pagination:** the SDK should offer an iterator over DRF `next` links with `page_size` up to 200, not hand-fed `page` arguments.
- **Download is not implemented server-side.** `FileViewSet.download` returns 501 until nginx is in place. Importing published files is a core DCC use, so decide whether the SDK reads from the share directly (via `get_production_path`/`client_path`) or waits for the download endpoint. I'd plan on the share path first.

**Client behaviour to design in from the start:**
- Explicit `ShepherdClient` instance and context object (task id, project root, user), with no `os.environ` and no import-time work.
- Blocking calls in the SDK. Add progress callbacks and a cancel flag, and let the plugin run them off the main thread, because Qt threading belongs in the plugin.
- A token store interface (memory by default, file or keyring optional) so credentials are never committed. Rotate the leaked password regardless of this decision.
- A mock-HTTP test suite (`responses`) that checks real URLs and payloads. The old tests patched the services themselves, which is why the broken endpoints went unnoticed.

## Decisions for you

1. **Packaging:** one package with the Maya, Nuke and Adobe adapters in separate repos depending on it, or adapters inside it? I'd do a separate core SDK, as you have now.
2. **Download strategy:** share read now, or wait for the nginx endpoint?
3. **Scope of v1:** I'd start with auth, read resources (tasks, versions, commits, files), and the publish and commit flows including transfer. Add comments, checklists and the rest later.

If you agree, I'll write a build plan for the SDK next, ordered by milestone, starting with `http` and `auth`, then `files`/`transfer`, then `publish`. Say so and I'll draft it. I'd also verify the login response shape in the server first.