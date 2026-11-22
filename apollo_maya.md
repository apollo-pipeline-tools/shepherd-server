# Apollo Maya integration: summary for the Shepherd migration

**Written for:** an engineer deciding how to port this code to the renamed "Shepherd" server, with no prior context on the repo.

## 0. Read this first

1. **This repo is a Maya plugin, not an SDK.** `d:\apollo_maya` is a Maya integration. It talks to the server through a separate package, **`apollo_sdk` 0.3**, which is pip-installed from `github.com/IsaacWorldTaker/apollo_sdk` at commit `0ab2fa4`. A copy of that package sits in `.venv/Lib/site-packages/apollo_sdk/`, and I read it there. Almost everything about the server contract lives in that package. Below, **[SDK]** marks the package and **[Plugin]** marks this repo.
2. **Credentials are committed.** A real username and password are hard-coded and committed to git in [core/client.py:11](core/client.py#L11), [tests/test_actions.py:11](tests/test_actions.py#L11), [tests/test_notifications.py:6](tests/test_notifications.py#L6) and [ui/file_list.py:333](ui/file_list.py#L333). `.env`, which holds the server and TUS URLs, is also tracked. Those credentials should be rotated whatever you decide about the port.
3. **The working tree is dirty, and one change breaks imports.** The uncommitted edit to [utils/scene_tools.py:21-25](utils/scene_tools.py#L21-L25) adds module-level code that uses `csv` and `results`, neither of which is defined. Importing that module raises `NameError`. Nothing imports it today.
4. **There are sibling repos I did not read:** `D:\apollo-server`, `D:\apollo_nuke` and `D:\apollo_js_sdk`. The server repo is the real source of truth for the endpoint shapes below.

---

## 1. Purpose and scope

**What it does.** It ties an artist's Maya session to a single Apollo **task**. From that it:
- names and saves the work file using a name the server generates;
- captures previews (screenshot, render, playblast, turntable);
- uploads the work file, previews, exports and the scene's dependencies;
- creates a **version** (on publish) or a **commit** (on save-to-server);
- imports or references published files by `media_id`;
- builds shot cameras and bookmarks from the frame ranges in the film hierarchy;
- runs pyblish scene checks.

**Which DCCs.**
- **[Plugin]:** Maya only. It uses `maya.cmds`, `pymel` in one place, `PySide2` and `shiboken2`. That means **Maya 2022–2024**; Maya 2025+ uses PySide6, so it is not supported. The `__pycache__` folders contain `cpython-39` files, which points to Maya 2023 in use.
- **[SDK]:** declares stub classes `MayaPipelineError` and `NukePipelineError` in `utils/exceptions.py`, which suggests a Nuke plugin was planned. A `D:\apollo_nuke` repo exists.

**What it deliberately does not do:** render-farm submission (there is a `TODO: handle deadline manager job creation`), offline mode, resumable uploads, and asset-library and export menu items, which are stubs and disabled in the menu.

**Runtime constraints:**

- **Python version.** The plugin needs ≥ 3.9 (`Path.is_relative_to`, `list[Path]` annotations). The SDK's directory packaging calls `Path.walk()`, which needs **3.12**, so that code path cannot run in any Maya. The dev venv is CPython 3.11.9.
- **Third-party packages:**
  - SDK, from its `METADATA`: `requests<3`, `urllib3<2`, `python-decouple`, `python-dotenv`, `keyring<23`, `tinydb`, and `aiohttp`, `yarl`, `multidict`, `frozenlist`, `aiosignal`. I could not find any use of `aiohttp` in the SDK code.
  - Plugin: `numpy`, **`cv2` (OpenCV, compiled)**, `pyblish`, `pyblish_lite`, `PySide2`, and `websockets` (in one test only).
  - Compiled: `cv2`, `numpy`, and the C extensions behind aiohttp, multidict and yarl.
- **Packaging and install.** There is no `setup.py`, `pyproject.toml` or `requirements.txt` in the plugin. `userSetup.py` at the repo root suggests the repo folder is put on `MAYA_SCRIPT_PATH`/`PYTHONPATH`, and Maya runs it at startup through `utils.executeDeferred(main)`. **I could not find how the dependencies get into mayapy.** Nothing is vendored; presumably they are pip-installed into Maya's site-packages or reached through `PYTHONPATH`.
- **Launcher environment variables.** These must be set before Maya starts, and nothing in the repo sets them: `PROJECT_ROOT`, `TASK_ID` and `USER_ID`. If `TASK_ID` is missing, `int(os.getenv('TASK_ID'))` in `Apollo.update_context()` crashes the import of `core.client`.

---

## 2. Folder and file layout

```
apollo_maya/                         (~6.6k LOC Python, excluding resources.py)
├─ userSetup.py            291  Maya entry: builds the "Apollo 13" menu, global window refs, scene_check
├─ .env                         SERVER_URL, TUS_URL (tracked!)
├─ core/
│  ├─ client.py             42  Module-level Apollo singleton; hard-coded login; update_context(); logger
│  ├─ file_handler.py      150  FileHandler singleton: name/path requests, publish(), copy to PROJECT_ROOT
│  └─ actions.py             6  Imports only (dead)
├─ utils/
│  ├─ uploader.py          173  Uploader singleton: upload/update queues, ThreadPoolExecutor(4)
│  ├─ maya_logger.py        88  Rotating file logger under %APPDATA%/Apollo (appears unused; SDK logger used)
│  └─ scene_tools.py        25  sha256 helper + broken uncommitted CSV code
├─ plugin/
│  ├─ controller/               Controllers (business logic per dialog)
│  │  ├─ publish_controller.py 132  PublishController.save / update_existing_version
│  │  ├─ commit_controller.py   85  CommitController.commit
│  │  ├─ import_controller.py  234  AlembicImportController, FileAddController (download + import/reference)
│  │  ├─ preview_controller.py 140  Preview creation/registration
│  │  └─ export_constroller.py  19  Empty stub (sic filename)
│  ├─ menu_items/               One class per menu action: builds UI + controller (BaseMenuItem template)
│  │  ├─ publish_menu.py   281  Publish dialog orchestration (main publish entry)
│  │  ├─ preview_menu.py   370  Previews dialog
│  │  ├─ collect_scene_menu.py 115 CollectSceneFiles: dependency check vs server, upload/update deps
│  │  ├─ link_files_menu.py  18  link_scene_files()
│  │  ├─ create_cameras.py   75  Shot cameras/bookmarks/sequencer from server frame ranges
│  │  ├─ reference_menu.py, commit_menu_item.py, enter_id_menu.py, export_camera_menu.py (PyQt5!)
│  │  └─ login_menu.py, save_menu.py   (empty)
│  ├─ preview/                  Artifact dataclass, ArtifactManager singleton, playblast/turntable/screen grab
│  │  ├─ preview_class.py  350  ArtifactFactory + Image/Render/Video/TurnTable/Export artifacts
│  │  ├─ turntable.py      233, screen_grabber.py 197, viewport_settings.py, camera_settings.py, playblast.py
│  │  ├─ base.py            66  @dataclass Artifact, ArtifactBase
│  │  └─ manager.py         38  ArtifactManager (session registry)
│  ├─ scene_check/ (untracked)  pyblish plugin factory + modelling checks
│  └─ utils/                    main_window(), list_scene helpers, empty scene_sanitizer
├─ ui/                          Hand-written PySide2 widgets (~2.4k LOC); ui/raw/*.ui Designer files
├─ views/                       login_dialog, previews_dialog
├─ resources/resources.py 632k  Compiled Qt resource (icons) – generated
├─ tests/                       3 ad-hoc scripts that hit a live server (not unit tests)
├─ docs/plugins_diagram.puml/png, class.uml   Architecture diagrams
└─ results.csv (4.8 MB), results2.csv, test_scene.mb, test_ui.py   Scratch artefacts

apollo_sdk/ (installed package, ~3.0k LOC excl. tests)
├─ client.py           159  Apollo facade/singleton: services, login/logout, context
├─ context.py          156  WorkingContext: current project/entity/task/user
├─ config/endpoints.py 123  APIEndpoints: every relative URL
├─ auth/authenticator.py 140, session.py 163   JWT login/refresh, session.json / keyring
├─ utils/http_client.py 305  requests wrapper, status→exception mapping, download
├─ utils/logger.py     476  ApolloLogger provider, HTTPLogger/AuthLogger mixins
├─ utils/validators.py 286  Payload validators (used only by test fixtures)
├─ utils/exceptions.py  59
├─ services/*.py       ~720  BaseService CRUD + File/Task/Version/Commit/Film/User/...
├─ models/*.py         ~320  Thin read-only wrappers over dicts
└─ tests/              ~1.9k  pytest + unittest.mock
```

---

## 3. Architecture and layering

```
 Maya menu (userSetup.py)
        │
 plugin/menu_items/*  ──►  ui/*, views/*         (PySide2 widgets)
        │
 plugin/controller/*  ──►  plugin/preview/* (Artifact, ArtifactManager, maya.cmds capture)
        │
 core/file_handler.py, utils/uploader.py, plugin/menu_items/collect_scene_menu.py
        │                        (+ direct shutil copy to PROJECT_ROOT share)
 core/client.py  (module-global `apollo_client`, `logger`)
        │
 ─────────────── apollo_sdk ───────────────
 Apollo (client.py) ─► services/*  ─► HttpClient ─► requests
        │                 │               ▲
        ├─► WorkingContext├─► models/*    │ headers
        └─► Authenticator ─────────────────┘ ─► SessionManager (session.json)
            config/endpoints.py used by services + authenticator
            utils/logger.py used by everything
```

| Layer | Module |
|---|---|
| Transport | [SDK] `utils/http_client.py` — `HttpClient` |
| Auth | [SDK] `auth/authenticator.py` — `Authenticator`; `auth/session.py` — `SessionManager`, `SecureSessionManager` |
| Config | [SDK] `config/endpoints.py` — `APIEndpoints`; [Plugin] `core/client.py` reads `SERVER_URL` via `decouple` |
| Models | [SDK] `models/*` — read-only property wrappers over `_data` dicts; services return **raw dicts**, not models |
| Services | [SDK] `services/*` — one class per resource |
| Cache/state | [SDK] `context.py` `WorkingContext`; [Plugin] `ArtifactManager`, `Uploader` queues, `os.environ` |
| DCC adapter | [Plugin] everything else |

**Public API a plugin author uses** (all of it reached through `core.client.apollo_client`):

```python
Apollo(base_url, session_name='apollo_sdk', enable_file_logging=False, timeout=30, log_directory=None)  # singleton
  .login(username, password) -> True           # raises AuthenticationError
  .logout(); .is_authenticated() -> bool        # is_authenticated does a GET each call
  .restore_session() -> bool; .refresh_token(); .set_auth_headers(tokens: dict)
  .update_context()                             # reads env TASK_ID, GET tasks/{id}/
  .context.current_task / current_entity / current_project / current_user
  .logger_provider.get_logger(name); .enable_debug_for_component(name)
  .tasks.new_file_name(task_id, work_suffix='', output_suffix='', is_master=False, version=None)
  .tasks.new_folder_path(task_id, folder_type, version=None)
  .tasks.last_version(task_id)
  .files.new_upload_file(file_instance: FileUpload, task_id=None, replace=False)
  .files.update(file_id, payload, files=None)
  .files.check_associated_files(payload)
  .files.link_files(target_id, data: list)
  .files.download_file(file_id, root_dir) -> str
  .files.get(id); .files.list(filters)
  .version.publish(payload); .version.update_files(version_id, payload)
  .commit.post(payload)
  .task_statuses.list(filters); .film.all_shots_for_sequence(id)
@dataclass FileUpload(path, file_type: 'wip'|'export'|'preview'|'other', last_modified, upload_result=None,
                      output_suffix='', work_suffix='', version=None, size=None, media_id=None, replace=False)
```

Everything else (`PackageHandler`, validators, logger internals, models) is internal or unused by the plugin.

**Design patterns in use:**
- **Singletons everywhere:** `Apollo`, `FileHandler`, `Uploader`, `ArtifactManager`, `MayaLogger`, `AssociatedFilesManager`. The last one is broken: `_instance` is never declared.
- **A facade client** (`Apollo`) that holds service objects.
- **Template-method** dialogs: `BaseMenuItem` calls `_setup_ui`, `_setup_controller`, `_connect_signals` and `_populate_initial_data`.
- **A factory** for previews: `ArtifactFactory.create_preview`.
- **Process-wide global state passed through `os.environ`:** `TASK_ID`, `USER_ID`, `PROJECT_ROOT` and `MEDIA_ID`. `MEDIA_ID` is written at runtime by `FileHandler.publish`.
- **Side effects at import:** `import core.client` performs a network login and fetches the task.

---

## 4. Server contract assumptions

All paths are relative to `SERVER_URL`, which defaults to `http://192.168.2.96:8000` in [core/client.py:5](core/client.py#L5). There is no API version prefix.

**Endpoints the plugin actually calls:**

| Method + path | Caller | Request | Response fields the client relies on |
|---|---|---|---|
| POST `auth/login/` | `Authenticator.login` (raw `requests`, **no timeout**) | JSON `{username, password}` | `access_token`, `refresh_token`, `expires_at`, `user{id,email,first_name,last_name}`; must be status **200** |
| POST `auth/token/refresh/` | `Authenticator.refresh_access_token` | `{refresh}` | same keys as login (`access_token`, not SimpleJWT's `access`) |
| GET `auth/is_authenticated/` | `Authenticator.is_authenticated` — **runs before every request** in `_prepare_request_kwargs` | Bearer | status 200 or anything else |
| POST `auth/logout/` | `Authenticator.logout` | `{refresh}` | 200 |
| GET `tasks/{id}/` | `Apollo.update_context` | – | `entity` (dict; `type=='AS'` gives Asset, otherwise Film; `name`, `start_frame`, `end_frame`, `type` in `SH`/`SQ`/`EP`), `assignee` (user dict), `project` (dict with `name`, `root_dir`), `type` (**dict** with `name` and `color`) |
| GET `tasks/{id}/new_name/` | `CommitController.get_file_path`, `PublishMenuItem.save_scene`, `FileHandler` | query `master`, `output_suffix`, `work_suffix`, `version` | dict keyed by file kind; `['wip']` is used |
| GET `tasks/{id}/new_path/` | `CommitController`, `BaseImportController.get_task_msc_dir` | query `folder_type`, `version` | **Inconsistent:** commit uses `resp['wip']`, while import treats `resp` as a path string. The path is relative to `PROJECT_ROOT`. |
| GET `tasks/{id}/last_version/` | `PublishController.get_last_version` | – | `id` |
| GET `task_status/?page_size=20` | Publish/Commit controllers | – | `results[]{id,name,color}`; only the first page is read |
| GET `film/?parent={id}&type=SH` | `CameraManagerMenuItem.get_all_shots` | – | `results[]{name,start_frame,end_frame}` |
| POST `file/upload/` | `FileService.new_upload_file`, via `Uploader._upload_file` | **multipart**: `file` + form fields `task, name, version, size, is_preview, is_export, is_resource, is_wip, metadata, work_suffix, output_suffix, replace` | `media_id`, `path` (**relative to PROJECT_ROOT**), `size`, `name` |
| PATCH `file/{media_id}/update_file/` | `Uploader._update_file` | multipart `file` + `version, size, last_modified` | stored as `upload_result` |
| POST `file/associated_files/` | `CollectSceneFiles.collect` | JSON `{ "<relpath>": {size, last_modified} }` | `{ "<relpath>": {status: match/missing/outdated, media_id, path} }` |
| PATCH `file/{media_id}/link/` | `link_scene_files` | JSON list of media_ids | ignored |
| GET `file/{media_id}/` | `AlembicImportController.download` | – | truthiness only |
| GET `file/{media_id}/download_url/` then GET of the returned URL | `FileService.download_file` → `HttpClient.download_with_progress` | – | body is an **absolute URL**; the download response must carry an **`X-File-Path`** header (relative path) |
| GET `file/?project=493&page=&page_size=&is_preview=False` | `FileListDialog.load_more_files` | – | `results`/`data`/list, plus `next` |
| GET `package/package_content/?media_id&task` | `FileService.make_package` (directory uploads; broken, see §5) | – | `{relpath: sha256}` |
| POST `versions/publish/` | `PublishController.save` | `{task, person, note, status, files:[media_id]}` | logged only |
| PATCH `versions/{id}/update_files/` | `PublishController.update_existing_version` | `{note, status, files:[{name, media_id}]}` | logged only |
| POST `commit/` | `CommitController.commit` | `{task, person, message, metadata:{filename,size,path}}` | logged only |
| WS `ws/notifications/?token=` | `tests/test_notifications.py` only | token in the query string | `{type, title}` |

The SDK defines about 40 more endpoints in `APIEndpoints` that the plugin never uses: users, roles, departments, assets, variations, checklist, comments, preferences, `upload_url` (TUS), and `last_published`.

**Multi-tenancy.** There is **no `studio_id` or tenant concept anywhere**, in either the SDK or the plugin. One thing is project-specific: **project id `493` is hard-coded** in [ui/file_list.py:255](ui/file_list.py#L255).

**Name-based coupling.** The client depends on `type` being a dict with `color` and `name`, on entity types `AS`/`SH`/`SQ`/`EP`, on the status name `'Review'` (the default selection in the publish dialog), on `results` and `next` (DRF-style pagination), and on the `X-File-Path` header.

**Behaviour:**

- **Authentication.** JWT bearer token.
  - Login stores the tokens in `%APPDATA%\apollo_adk\session.json` in plain text. The folder name really is "adk".
  - `SecureSessionManager` (keyring-based) exists but is not used.
  - The plugin never calls `restore_session`.
  - **There is no automatic refresh.** A 401 raises `AuthenticationError`. Worse, when `is_authenticated()` is false the auth header is silently left off, so an expired token produces an unauthenticated request and then a 401.
  - Each API call costs **two HTTP round trips**: the auth check plus the real request.
- **Pagination.** None in the SDK. Callers pass `page` and `page_size` by hand.
- **Filtering.** Query parameters pass straight through, with `None` values dropped.
- **Retries and idempotency.** None in HTTP. `Uploader` re-queues a failed file without retrying it immediately, so the file stays in the singleton's queue and gets uploaded on the *next* publish (§5).
- **Timeouts.** 30 s on `HttpClient`. **There is no timeout** on any auth call. There is no rate-limit handling.
- **Error mapping** in `HttpClient._handle_response_errors`:
  - 401 → `AuthenticationError`
  - 403 → `AuthorizationError`
  - 404 → `NotFoundError`
  - 400 → `ResponseError` (raw body in the message)
  - ≥500 → `ServerError` (calls `response.json()` and can itself throw)
  - other non-OK statuses → `ApolloSDKError`
  - The server's error JSON is **not parsed into fields**. `ValidationError(field_errors)` exists but is never raised.
  - `requests.RequestException` becomes the **built-in** `ConnectionError`, not the SDK class of the same name, which is not imported in `http_client.py`.
  - Exception hierarchy: `ApolloSDKError` → `AuthenticationError`, `ResponseError`, `AuthorizationError`, `NotFoundError`, `ValidationError`, `ConnectionError`, `ServerError`, `MayaPipelineError`, `NukePipelineError`.
- **Naming and paths.**
  - The **server generates file names** (`new_name`) and **folders** (`new_path`), and on upload it returns `path`.
  - The client knows only `PROJECT_ROOT`, an environment variable that is the local mount of the storage share, and joins server-relative paths onto it.
  - There is **no Windows/Linux/Mac path mapping**. `Project.root` (`root_dir`) exists in the model but is never used.
  - The plugin *refuses* to publish if any scene dependency lies outside `PROJECT_ROOT` (`CollectSceneFiles._check_files_root`).

---

## 5. File transfer

**How files move: both HTTP upload and a direct copy to the share.**
1. The file is POSTed to `file/upload/` as a single multipart request. The whole file goes in one request: TUS chunking for files over 10 MB is fully commented out, though `.env` still has `TUS_URL`.
2. Then `FileHandler._handle_file_publish` **`shutil.copy2`s the local file to `PROJECT_ROOT/<upload_result.path>`**, after a `makedirs`.

So the client writes into the server's storage tree itself. The new server must either keep that model or the copy should be dropped.

**Upload details:**
- **Threads:** `ThreadPoolExecutor(max_workers=4)` in `Uploader._process_queue`.
- **Hashing:** sha256. It is used only in `PackageHandler` (directory/zip diffs) and in the unused helpers `utils/scene_tools.calculate_file_hash` and `FileService.calculate_hash`. **Ordinary uploads are not hashed.** Dependency change detection uses `size` + `last_modified`, compared on the server.
- **Progress:** download only, and it `print`s percentages. There is no upload progress, no resume, no atomic temp-then-rename on the share copy, and no read-only handling.
- **Previews:** written to `tempfile.gettempdir()` under random names (`make_temp_path`), then uploaded as `file_type='preview'`. Thumbnails are held in memory as numpy arrays on `Artifact`.
- **Sequences and bundles:** a directory path triggers `make_package`, which builds a diff zip against the server's `package_content`. **That path cannot work.** It calls `self.calculate_hashu` (a typo), `self.calculate_directory_checksums` (does not exist) and `Path.walk` (Python 3.12 only), and the module-level `calculate_hash` uses `time`, which is never imported. There is no image-sequence handling.
- **Multipart quirks (likely; please verify against the server).** `requests` encodes form fields as strings, so booleans arrive as `"True"`/`"False"`. A dict passed as `metadata` gets iterated by key rather than serialised.
- **Uploads fail silently.** `FileService.new_upload_file` **catches every exception, logs it at error level and returns `None`**. It also never closes the file handle it opens.

**Publish flow, step by step** ([plugin/menu_items/publish_menu.py:232](plugin/menu_items/publish_menu.py#L232)):
1. `CollectSceneFiles().list_all_associated_files()` aborts the publish if any dependency is outside `PROJECT_ROOT`.
2. `save_scene()` does GET `new_name` and saves the scene as `<name>['wip'].mb`. This is a bare name, so it lands relative to the workspace. `CommitController` builds a full path with `new_path` instead; the two are inconsistent.
3. A comment is required.
4. **New version** (neither "update" checkbox ticked):
   1. Every artifact goes into the `Uploader` queue.
   2. `PublishController.save` → `FileHandler.publish` → parallel POST `file/upload/` (with `version=None`) → copy each file to the share → set `os.environ['MEDIA_ID']` from the wip file.
   3. `CollectSceneFiles.collect()` → POST `associated_files` → upload missing dependencies (and outdated ones, see the bug below) → PATCH `file/{MEDIA_ID}/link/` with the dependency media ids.
   4. **Only then** POST `versions/publish/ {files:[media_ids]}`.

   There is **no reserve-version step**. The version is created after the uploads.
5. **Update existing version:**
   1. `uploader.version_id = last_version.id`.
   2. The wip file is queued with `replace=True`.
   3. The scene is saved again, files are uploaded with `version=<id>`, then PATCH `versions/{id}/update_files/`.
6. **Master/latest:** `new_name` accepts `is_master`, but it is never passed as `True`. I found no master or latest pointer logic on the client.

**Failure behaviour: no rollback.**
- If any upload fails, `upload_result` is `None`. `PublishController.save` then raises a `TypeError` on `['media_id']` *after* the other files have already been uploaded and copied, leaving orphans both on the server and on the share.
- The failed file stays in the singleton queue and is uploaded with the next publish, possibly against a different version.
- The success dialog appears whenever no exception propagates.

**Bugs in this path:**
- `Uploader.add_to_update_queue` writes to **`upload_queue`**, not `update_queue` ([utils/uploader.py:97](utils/uploader.py#L97)). As a result, "outdated" dependencies are re-POSTed as new uploads instead of PATCHed, and `update_files()` always processes an empty queue.
- `FileHandler.generate_new_task_file_name` passes keyword arguments `new_file_name` does not accept, so it raises `TypeError`.
- `FileHandler.upload_file` calls `handle_file_publish`, which does not exist.
- `FileService.links`, `unlink_files` and `last_published_file` put their arguments inside `.format()` calls by mistake.
- `FilmService.create/update/delete` and `CommentService.update/delete` hit **`projects/`** endpoints.
- `UserService.delete` hits `user/info/`.

---

## 6. DCC integration surface

**Threading:**
- Everything runs on Maya's main thread.
- The upload pool is entered with a blocking `with ThreadPoolExecutor(...)`, so **Maya freezes for the whole upload**. The workers only do HTTP, never `maya.cmds`, which is correct.
- There are no QThreads, no asyncio and no event loops. The one exception is the websocket test.
- `screen_grabber` uses `maya.utils.executeDeferred`.
- `userSetup.login()` calls `QApplication(sys.argv)` inside Maya, where a QApplication already exists. This will probably fail. Login is effectively replaced by the hard-coded login at import.

**Qt binding:** PySide2 is used directly throughout. `export_camera_menu.py` and its UI import **PyQt5** instead, and there are commented-out PyQt5 imports elsewhere.

**Configuration:**
- `.env`/environment via `python-decouple`: `SERVER_URL` (and `TUS_URL`, now unused).
- Launcher environment variables: `PROJECT_ROOT`, `TASK_ID`, `USER_ID`.
- The "Enter task ID" menu sets `os.environ['TASK_ID']` but **does not call `update_context()`**, so the context, the menu-bar label and the camera tools keep pointing at the old task.

**Logging:** `ApolloLogger` (SDK) through `apollo_client.logger_provider.get_logger('maya')`, with a debug toggle in the menu. `utils/maya_logger.py` is a parallel implementation that nothing uses. There are several `logger.error` calls that log non-errors.

**Isolation:** the core SDK has no Maya imports, which is good. On the plugin side, `core/`, `utils/uploader.py` and `plugin/preview/base.py` are nearly DCC-free, apart from `numpy` in `Artifact`, but they reach into `os.environ` and module-level singletons.

**Local state:**
- `session.json` (tokens);
- `%APPDATA%\Apollo\...` and SDK log files;
- preview files in the system temp folder;
- the in-memory `ArtifactManager`, `Uploader` queues and `WorkingContext`;
- the `mediaId` string attribute on imported or referenced Maya nodes (`add_attribute`), which links scene nodes back to server files.

There is **no offline mode**: importing `core.client` with the server unreachable throws during Maya startup.

---

## 7. Quality and history

**Tests:**
- **[Plugin]:** three scripts in `tests/`, none of them pytest tests. They log into a **live server** with real credentials, use machine-specific paths, and `test_actions.py` calls a method that does not exist. There are no assertions on publish behaviour.
- **[SDK]:** pytest + `unittest.mock.patch`, about 1.9k LOC covering client, auth, session, logger and requests. Most tests **patch the service methods themselves**, so the HTTP layer and the URL building are barely exercised. The bugs listed above would not be caught. Fixtures in `tests/fixtures/*_endpoints.py` simulate endpoints and use the validators.
- **To run:** `pytest` inside the SDK checkout. I did not run anything, since this was a read-only task.

**Documentation:** no README in either location that I could find. There are PlantUML diagrams (`docs/plugins_diagram.puml/png`, `class.uml`), docstrings in places, and `.ui` Designer files.

**Git history (35 commits, all `FEAT`/`CHORE`):** previews UI, then publish UI, logger, task-ID entry, version update, uploader, import/export controllers, turntable cameras, scene check, then commit. Mostly UI work. The server contract was added incrementally ("file update in publish", "version update").

**TODO, FIXME and TEMP markers:**
- the hard-coded login in `core/client.py` ("TEMP for inside maya");
- "only output files have suffixes" in `file_handler.py:121` and `uploader.py:63`;
- the Deadline TODO;
- camera selection in `preview_menu.py:113`;
- user-defined viewport prefs in `viewport_settings.py:69`;
- "TEMPORARY" blocks in `ui/base_list_item.py`.

**Dead code:** `core/actions.py`, `export_constroller.py`, `login_menu.py`, `save_menu.py`, `scene_sanitizer.py`, `maya_logger.py`, `FileHandler.upload_file` and `generate_new_task_file_name`, the TUS code in the SDK, `SecureSessionManager`, the validators (outside tests), `models/system.py`, and `Project.get_shots_by_sequence` (calls `client.shots`, which does not exist).

**Pain points I can infer.** I did not find any recorded complaints from DCC artists.
- Maya freezes during uploads.
- Startup breaks without the right environment variables or a reachable server.
- Context goes stale after "Enter task ID".
- Partial publishes are left behind on failure.
- Errors are swallowed and only show up in log files.

**What I would keep:**
- Server-generated names and paths. The client never invents path conventions, which makes a rename to Shepherd far easier.
- A single endpoint table (`APIEndpoints`).
- Mapping HTTP status codes to typed exceptions.
- The Artifact/ArtifactManager/Factory split for previews.
- The template-method dialogs.
- The `associated_files` dependency check (size + mtime).
- The `mediaId` node attribute.
- A Maya-free SDK core.

**What I would change, and why:**
1. **Use a `requests.Session` with automatic refresh on 401 and no per-call `is_authenticated` check.** That halves latency and handles token expiry.
2. **Remove import-time side effects and `os.environ` as the state bus.** Use an explicit `Context(task_id, project_root, user_id)` object, so changing the task works and tests become possible.
3. **Make publish transactional:** reserve the version, upload against it, then finalise, with cleanup on failure. That ends the orphaned files.
4. **Decide whether files go through HTTP or the share.** Doing both doubles the I/O and gives two sources of truth.
5. **Run uploads off the main thread** (QThread or executor with Qt signals for progress), with chunked or resumable upload for large files.
6. **Parse the server's error JSON into `ValidationError` and friends,** and stop swallowing exceptions in `new_upload_file`.
7. **Drop the scattered singletons** in favour of one composition root, and **add HTTP-level tests** (`responses` or `requests-mock`) that check real URLs and payloads.

---

## 8. Size and risk

- **Plugin:** about 60 Python files, about 6.6k LOC, not counting the 632k-line generated `resources.py`.
- **SDK:** about 30 modules, about 3.0k LOC of code plus about 1.9k LOC of tests.

**Coupled to the old server:**
- the whole SDK `config`/`auth`/`services` layer;
- `core/file_handler.py`, `utils/uploader.py`, `collect_scene_menu.py`, `link_files_menu.py`;
- the publish, commit and import controllers;
- `create_cameras.py` (film fields);
- `ui/file_list.py` (pagination shape, project 493);
- `userSetup.add_scene_tooltip` (task `type` dict).

**Server-agnostic:** the preview stack, scene checks, UI widgets, `ArtifactManager`, and the Maya helper functions.

---

## Reuse vs rewrite

| Module | Tied to old server? | Recommendation |
|---|---|---|
| SDK `config/endpoints.py` | Yes | **Adapt** (rewrite the table for Shepherd; keep the pattern) |
| SDK `utils/http_client.py` | Partly (status mapping, `X-File-Path`) | **Adapt** (Session, auto-refresh, error JSON parsing, fix `ConnectionError`) |
| SDK `auth/authenticator.py`, `session.py` | Yes (token field names, endpoints) | **Adapt/rewrite** (refresh-on-401, timeouts, keyring by default) |
| SDK `services/file_service.py` | Yes | **Rewrite** (broken packaging, swallowed errors, no chunking) |
| SDK `services/task_service.py` (Task/Version/Commit) | Yes | **Adapt** |
| SDK other services (film, user, comment, project, asset) | Yes | **Adapt** (fix wrong endpoints) or **drop** the ones unused by DCCs |
| SDK `models/*`, `context.py` | Partly (field names, `AS`/`SH` codes) | **Adapt** |
| SDK `utils/exceptions.py` | No | **Reuse as is** (drop the DCC stubs) |
| SDK `utils/logger.py` | No | **Reuse** (possibly simplify) |
| SDK `utils/validators.py`, `tests/` | Yes | **Drop/rewrite** with HTTP-level mocks |
| `core/client.py` | Yes (import-time login) | **Rewrite** (remove credentials and side effects) |
| `core/file_handler.py` | Yes (share copy, relative paths) | **Rewrite** |
| `utils/uploader.py` | Partly | **Adapt** (fix queue bug, move off main thread, add progress) |
| `plugin/menu_items/collect_scene_menu.py`, `link_files_menu.py` | Yes (`associated_files`, link) | **Adapt** |
| `plugin/controller/publish_controller.py`, `commit_controller.py` | Yes | **Rewrite** around a transactional publish |
| `plugin/controller/import_controller.py` | Partly (download flow) | **Adapt** |
| `plugin/menu_items/create_cameras.py` | Partly (film fields) | **Adapt** |
| `plugin/menu_items/publish_menu.py`, other menu items | Partly (status names, env vars) | **Adapt** |
| `plugin/preview/*` | No | **Reuse as is** |
| `plugin/scene_check/*` | No | **Reuse** (commit it first; it is untracked) |
| `ui/*`, `views/*`, `resources/` | Mostly no (`ui/file_list.py` partly: project 493, paging) | **Reuse** (rebrand the icons and the "Apollo 13" label; fix `file_list`) |
| `plugin/utils/*` | No | **Reuse** |
| `userSetup.py` | Partly | **Adapt** (menu stays; login, context and tooltip change) |
| `utils/maya_logger.py`, `utils/scene_tools.py`, `core/actions.py`, `export_constroller.py`, empty menu stubs, `tests/*.py`, `results*.csv`, `test_ui.py` | No | **Drop** |

**Open questions** I could not settle from this repo:
- How dependencies are installed into mayapy.
- Whether the server expects booleans in the multipart upload as strings.
- What `download_url` actually returns.
- Whether the new server still expects clients to write directly to the share.

`D:\apollo-server` should answer the server-side ones.