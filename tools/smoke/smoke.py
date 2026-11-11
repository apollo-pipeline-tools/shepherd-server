#!/usr/bin/env python3
"""
Manual smoke test for a live shepherd server. Not part of pytest.

    python smoke.py --base http://localhost:8000 --email artist@dev.local --password dev

Needs Python 3.10+ and `requests`. See README.md.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import secrets
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path

try:
    import requests
except ImportError:  # pragma: no cover
    sys.exit("This script needs the 'requests' package: pip install requests")

API = "/api/v1"
SEED_PROJECT = "smoke-seed"
SMOKE_USERS = {
    "supervisor": "smoke_supervisor",
    "staff": "smoke_staff",
    "outsider": "smoke_outsider",
    "client": "smoke_client",
}
SEED_HINT = (
    "docker compose exec shepherd python manage.py seed_smoke --password <pw>\n"
    "(DEBUG servers only; then pass the same <pw> as --smoke-password, default 'smoke')"
)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rb(n: int = 64) -> bytes:
    return os.urandom(n)


class Resp:
    def __init__(self, status, body, method="", path=""):
        self.status = status
        self.body = body
        self.method = method
        self.path = path

    @property
    def code(self):
        return self.body.get("code") if isinstance(self.body, dict) else None

    @property
    def id(self):
        return self.body.get("id") if isinstance(self.body, dict) else None

    def rows(self):
        if isinstance(self.body, dict) and "results" in self.body:
            return self.body["results"]
        return self.body if isinstance(self.body, list) else []

    def short(self, n=160):
        text = (
            json.dumps(self.body, default=str)
            if not isinstance(self.body, str)
            else self.body
        )
        return text if len(text) <= n else text[:n] + "..."


class Api:
    UA = "shepherd-smoke"  # set per run; the server-side cleanup finds this run's login sessions by it

    def __init__(self, base, label, verbose=False):
        self.base = base.rstrip("/")
        self.label = label
        self.verbose = verbose
        self.s = requests.Session()
        self.access = None
        self.refresh = None
        self.user = None

    def login(self, username, password):
        r = self.call(
            "POST",
            "/auth/token/",
            json={"username": username, "password": password},
            auth=False,
        )
        if r.status == 200:
            self.access, self.refresh = r.body["access"], r.body["refresh"]
            me = self.call("GET", "/users/me/")
            self.user = me.body if me.status == 200 else None
        return r

    def call(
        self,
        method,
        path,
        *,
        json=None,
        data=None,
        files=None,
        params=None,
        headers=None,
        auth=True,
    ):
        h = dict(headers or {})
        h.setdefault("User-Agent", self.UA)
        if auth and self.access:
            h["Authorization"] = f"Bearer {self.access}"
        try:
            resp = self.s.request(
                method,
                self.base + API + path,
                json=json,
                data=data,
                files=files,
                params=params,
                headers=h,
                timeout=120,
            )
            try:
                body = resp.json() if resp.content else None
            except ValueError:
                body = resp.text[:300]
            r = Resp(resp.status_code, body, method, path)
        except requests.RequestException as exc:
            r = Resp(0, f"connection error: {exc}", method, path)
        if self.verbose:
            shown = r.short(1500)
            for secret in (self.access, self.refresh):  # keep tokens out of pasted logs
                if secret:
                    shown = shown.replace(secret, "<token>")
            print(f"      {self.label}: {method} {path} -> {r.status} {shown}")
        return r

    def get(self, path, **kw):
        return self.call("GET", path, **kw)

    def post(self, path, **kw):
        return self.call("POST", path, **kw)

    def patch(self, path, **kw):
        return self.call("PATCH", path, **kw)

    def delete(self, path, **kw):
        return self.call("DELETE", path, **kw)


class Smoke:
    def __init__(self, args):
        self.args = args
        self.sfx = secrets.token_hex(3)
        Api.UA = f"shepherd-smoke/{self.sfx}"
        self.staging_keys = []  # blobs parked via /files/staging/; they have no database row
        self.results = []  # (status, label)
        self.ctx = {}
        self.cleanup = []  # (api, path, what)
        self.admin = Api(args.base, "admin", args.v)
        self.sup = Api(args.base, "supervisor", args.v)
        self.staff = Api(args.base, "staff", args.v)
        self.outsider = Api(args.base, "outsider", args.v)
        self.client = Api(args.base, "client", args.v)

    # ---------------------------------------------------------------- output
    def _line(self, status, label, detail):
        self.results.append((status, label))
        print(f"[{status}] {label} - {detail}")
        if self.args.step:
            input("      (Enter to continue) ")

    def check(self, label, r, status, code=None, test=None):
        """Request check: expected status (int or tuple), optional error code, optional (description, fn(body))."""
        want = (status,) if isinstance(status, int) else tuple(status)
        exp = "/".join(str(s) for s in want) + (f" {code}" if code else "")
        got = f"{r.status}" + (f" {r.code}" if r.code else "")
        ok = r.status in want and (code is None or r.code == code)
        why = ""
        if ok and test is not None:
            desc, fn = test
            try:
                passed = bool(fn(r.body))
            except (
                Exception
            ) as exc:  # a missing key is a failed expectation, not a crash
                passed, desc = False, f"{desc} ({type(exc).__name__}: {exc})"
            if not passed:
                ok, why = False, f"; wanted {desc}"
            else:
                exp += f" and {desc}"
        if ok:
            self._line("PASS", label, f"expected {exp}, got {got}")
        else:
            self._line("FAIL", label, f"expected {exp}, got {got}{why} :: {r.short()}")
        return ok

    def ok(self, label, cond, expected, got=""):
        if cond:
            self._line(
                "PASS", label, f"expected {expected}" + (f", got {got}" if got else "")
            )
        else:
            self._line("FAIL", label, f"expected {expected}, got {got}")
        return bool(cond)

    def skip(self, label, reason):
        self._line("SKIP", label, reason)

    # ---------------------------------------------------------------- helpers
    def n(self, base):
        """A name unique to this run (matches ^[a-z0-9][a-z0-9_-]*$)."""
        return f"{base}{self.sfx}"

    def need(self, label, *keys):
        missing = [k for k in keys if not self.ctx.get(k)]
        if missing:
            self.skip(label, f"depends on {', '.join(missing)}, which is not available")
            return False
        return True

    def keep(self, key, r, ok_status=(200, 201)):
        if r.status in ok_status and isinstance(r.body, dict) and r.id:
            self.ctx[key] = r.id
        return r

    def upload(self, who, role, filename, content, **fields):
        data = {"role": role, "hash": sha(content)}
        data.update({k: v for k, v in fields.items() if v is not None})
        return who.post(
            "/files/upload/", data=data, files={"file": (filename, content)}
        )

    def wait_copy(self, file_id, seconds=15):
        """Poll until the file's production copy is done (inline mode is instant)."""
        end = time.time() + seconds
        r = None
        while time.time() < end:
            r = self.admin.get(f"/files/{file_id}/")
            if r.status == 200 and r.body.get("save_status") == "copy_successful":
                return True
            time.sleep(0.5)
        return False

    def find_user(self, username):
        r = self.admin.get("/users/", params={"page_size": 200})
        for u in r.rows():
            if u["username"] == username:
                return u
        return None

    # ---------------------------------------------------------------- setup
    def setup(self):
        a = self.args
        if self.args.verbose_setup:
            print("setup:")
        username = a.username or a.email.split("@")[0]
        r = self.admin.login(username, a.password)
        if r.status != 200 and not a.username:
            r = self.admin.login(a.email, a.password)
        if r.status == 0:
            sys.exit(f"Cannot reach {a.base}: {r.body}")
        if r.status != 200:
            sys.exit(
                f"Admin login failed ({r.status}). The login field is the USERNAME; use --username "
                f"if it is not '{username}'."
            )
        if not (self.admin.user and self.admin.user.get("role")):
            print("note: could not read the admin's profile")
        missing = []
        for key, uname in SMOKE_USERS.items():
            api = getattr(self, key if key != "supervisor" else "sup")
            lr = api.login(uname, a.smoke_password)
            if lr.status != 200:
                missing.append(uname)
        if missing:
            sys.exit(
                f"Smoke users missing or wrong password: {', '.join(missing)}.\n"
                f"The API cannot create roles, so create them on the server with:\n{SEED_HINT}"
            )
        self.ctx["staff_id"] = self.staff.user["id"]
        self.ctx["sup_id"] = self.sup.user["id"]
        self.ctx["outsider_id"] = self.outsider.user["id"]
        self.ctx["client_id"] = self.client.user["id"]
        self.ctx["staff_role"] = self.staff.user["role"]
        staff_row = self.find_user("smoke_staff")
        deps = (staff_row or {}).get("departments") or []
        if deps:
            self.ctx["dept"] = deps[0]
        # the seed project: smoke_client is attached; the API has no route for that
        for p in self.admin.get("/projects/", params={"page_size": 200}).rows():
            if p["code"] == SEED_PROJECT:
                self.ctx["proj"] = p["id"]
        if not self.ctx.get("proj"):
            sys.exit(
                f"Project '{SEED_PROJECT}' not found; run seed_smoke:\n{SEED_HINT}"
            )
        # the API has no asset type route either; the seed asset carries one
        for asset in self.admin.get(
            "/assets/", params={"project": self.ctx["proj"], "page_size": 200}
        ).rows():
            if asset["name"] == "smokeseed":
                self.ctx["asset_type"] = asset["type"]
        # staff and supervisor must be on the project team for scoping to let them in
        for uid in (self.ctx["staff_id"], self.ctx["sup_id"]):
            self.admin.post(
                f"/projects/{self.ctx['proj']}/team/", json={"user_id": uid}
            )
        self.admin.patch(f"/projects/{self.ctx['proj']}/", json={"store_wip": True})
        print(
            f"run suffix: {self.sfx}   project: {SEED_PROJECT} ({self.ctx['proj']})\n"
        )

    # ---------------------------------------------------------------- builders
    # Each creates one fixture, stores its id in ctx and returns the response; sections
    # call them as the check itself, ens() calls them quietly when a section runs alone.
    def b_tasktype(self):
        return self.keep(
            "tasktype",
            self.admin.post(
                "/tasktypes/",
                json={
                    "name": f"Smoke {self.sfx}",
                    "short_name": self.n("st"),
                    "color": "#112233",
                    "department": self.ctx["dept"],
                    "dcc_tool": "maya",
                    "type": "production",
                    "rank": 1,
                },
            ),
        )

    def b_status(self, key, client_allowed):
        return self.keep(
            key,
            self.admin.post(
                "/taskstatuses/",
                json={
                    "name": f"{key} {self.sfx}",
                    "short_name": f"{key}{self.sfx}",
                    "color": "#223344",
                    "is_artist_allowed": True,
                    "is_client_allowed": client_allowed,
                    "priority": 5,
                },
            ),
        )

    def b_priority(self):
        return self.keep(
            "prio",
            self.admin.post(
                "/prioritylevels/",
                json={"name": f"Smoke {self.sfx}", "rank": 9, "color": "#445566"},
            ),
        )

    FTYPES = {
        "scene": ("smk_scene", ["ma", "mb"]),
        "cache": ("smk_cache", ["abc"]),
        "image": ("smk_image", ["png", "exr"]),
        "blob": ("smk_blob", ["dat", "bin"]),
    }

    def b_ftype(self, key):
        name, exts = self.FTYPES[key]
        r = self.admin.post(
            "/filetypes/",
            json={"name": f"{name}_{self.sfx}", "extensions": exts, "package": False},
        )
        if r.status == 201:
            self.ctx[f"ft_{key}"] = r.body["name"]
        return r

    def b_cut(self, key, type_, name, parent_key=None, upper=False):
        body = {
            "project": self.ctx["proj"],
            "name": name.upper() if upper else name,
            "type": type_,
            "start_frame": 1001,
            "end_frame": 1010,
        }
        if parent_key:
            body["parent"] = self.ctx[parent_key]
        return self.keep(key, self.sup.post("/cutunits/", json=body))

    def b_cuts(self):
        self.b_cut("ep", "episode", self.n("ep"))
        self.b_cut("seq", "sequence", self.n("sq"), "ep")
        self.b_cut("shot_pt", "shot", self.n("sh"), "seq", upper=True)
        self.b_cut("shot_t", "shot", self.n("sx"), "ep")
        self.b_cut("shot_tc", "shot", self.n("sy"), "ep")

    def b_task(self, key, parent_field, parent_key, status_key="st_wip"):
        return self.keep(
            key,
            self.sup.post(
                "/tasks/",
                json={
                    "type": self.ctx["tasktype"],
                    parent_field: self.ctx[parent_key],
                    "status": self.ctx[status_key],
                    "priority": self.ctx["prio"],
                },
            ),
        )

    def ens(self, *keys):
        """Quietly build missing fixtures; True when all keys are present afterwards."""
        steps = {
            "tasktype": self.b_tasktype,
            "st_wip": lambda: self.b_status("st_wip", False),
            "st_cli": lambda: self.b_status("st_cli", True),
            "prio": self.b_priority,
            "ft_scene": lambda: self.b_ftype("scene"),
            "ft_cache": lambda: self.b_ftype("cache"),
            "ft_image": lambda: self.b_ftype("image"),
            "ft_blob": lambda: self.b_ftype("blob"),
            "ep": self.b_cuts,
            "task_pt": lambda: self.b_task("task_pt", "cut_unit", "shot_pt"),
            "task_t": lambda: self.b_task("task_t", "cut_unit", "shot_t"),
            "task_tc": lambda: self.b_task("task_tc", "cut_unit", "shot_tc", "st_cli"),
            "commit1": self.b_commit1,
            "tc_pub": self.b_tc_flow,
        }
        deps = {
            "task_pt": ("tasktype", "st_wip", "prio", "shot_pt"),
            "task_t": ("tasktype", "st_wip", "prio", "shot_t"),
            "task_tc": ("tasktype", "st_cli", "prio", "shot_tc"),
            "commit1": ("task_pt", "ft_scene", "ft_image"),
            "tc_pub": ("task_tc", "ft_scene"),
            "shot_pt": ("ep",),
            "shot_t": ("ep",),
            "shot_tc": ("ep",),
            "seq": ("ep",),
        }
        for key in keys:
            if self.ctx.get(key):
                continue
            for dep in deps.get(key, ()):
                self.ens(dep)
            if key in steps:
                try:
                    steps[key]()
                except (KeyError, TypeError):
                    pass  # a dependency is missing; need() reports it as a skip
        return all(self.ctx.get(k) for k in keys)

    def b_commit1(self):
        """A commit on the publish task holding a wip file and a preview."""
        c = self.staff.post(
            "/commits/", json={"task": self.ctx["task_pt"], "message": "smoke"}
        )
        if c.status != 201:
            return c
        self.ctx["commit1"] = c.id
        w = self.upload(
            self.staff,
            "wip",
            "scene.ma",
            rb(),
            commit_id=c.id,
            file_type_name=self.ctx["ft_scene"],
        )
        if w.status == 201:
            self.ctx["wip1"] = w.id
        p = self.upload(
            self.staff,
            "preview",
            "prv.png",
            rb(),
            commit_id=c.id,
            file_type_name=self.ctx["ft_image"],
        )
        if p.status == 201:
            self.ctx["prev1"] = p.id
        return c

    def b_tc_flow(self):
        """Client-visible task with a wip, a publish (source = the wip) and a master."""
        t = self.ctx["task_tc"]
        v = self.staff.post("/versions/", json={"task": t})
        c = self.staff.post("/commits/", json={"task": t, "message": "client flow"})
        if v.status != 201 or c.status != 201:
            return v
        w = self.upload(
            self.staff,
            "wip",
            "cw.ma",
            rb(),
            commit_id=c.id,
            file_type_name=self.ctx["ft_scene"],
        )
        p = self.upload(
            self.staff,
            "publish",
            "cp.ma",
            rb(),
            version_id=v.id,
            task_id=t,
            file_type_name=self.ctx["ft_scene"],
            source_file_id=w.id if w.status == 201 else None,
        )
        if w.status != 201 or p.status != 201:
            return p
        self.wait_copy(p.id)
        f = self.staff.post(
            f"/tasks/{t}/publish/", json={"version_id": v.id, "file_ids": [p.id]}
        )
        if f.status == 200:
            self.ctx.update(tc_version=v.id, tc_wip=w.id, tc_pub=p.id)
            m = self.admin.get("/files/", params={"task": t, "role": "master"}).rows()
            if m:
                self.ctx["tc_master"] = m[0]["id"]
        return f

    # ---------------------------------------------------------------- sections
    def s0(self):
        a = self.args
        username = a.username or a.email.split("@")[0]
        anon = Api(a.base, "anon", a.v)
        r = anon.login(username, a.password)
        if r.status != 200 and not a.username:
            r = anon.login(a.email, a.password)
        self.check(
            "0.token",
            r,
            200,
            test=("access and refresh tokens", lambda b: b["access"] and b["refresh"]),
        )
        self.check(
            "0.bad_password",
            Api(a.base, "anon", a.v).login(username, "wrong-" + self.sfx),
            401,
        )
        if r.status == 200:
            self.check(
                "0.refresh",
                anon.post(
                    "/auth/token/refresh/", json={"refresh": anon.refresh}, auth=False
                ),
                200,
                test=("a new access token", lambda b: b["access"]),
            )
            self.check(
                "0.me",
                anon.get("/users/me/"),
                200,
                test=("the admin's own record", lambda b: b["id"] == anon.user["id"]),
            )
            second = Api(a.base, "anon2", a.v)
            second.login(
                username if a.username or r.status == 200 else a.email, a.password
            )
            lo = second.post("/auth/logout/", json={"refresh": second.refresh})
            self.check("0.logout", lo, 204)
            self.check(
                "0.refresh_revoked",
                second.post(
                    "/auth/token/refresh/", json={"refresh": second.refresh}, auth=False
                ),
                401,
            )
        else:
            for n in ("refresh", "me", "logout", "refresh_revoked"):
                self.skip(f"0.{n}", "login failed")
        self.check(
            "0.no_token", Api(a.base, "anon", a.v).get("/users/me/", auth=False), 401
        )
        self.check(
            "0.garbage_token",
            Api(a.base, "anon", a.v).get(
                "/users/me/", headers={"Authorization": "Bearer nope"}, auth=False
            ),
            401,
        )

    def s1(self):
        c = self.ctx
        self.check("1.admin_list", self.admin.get("/users/"), 200)
        self.check("1.staff_list", self.staff.get("/users/"), 200)
        self.check("1.client_list", self.client.get("/users/"), 403)
        self.check(
            "1.staff_retrieve_other", self.staff.get(f"/users/{c['sup_id']}/"), 200
        )
        self.check("1.client_retrieve", self.client.get(f"/users/{c['sup_id']}/"), 403)
        self.check(
            "1.other_hides_site",
            self.staff.get(f"/users/{c['sup_id']}/"),
            200,
            test=("no 'site' on a colleague", lambda b: "site" not in b),
        )
        self.check(
            "1.self_patch_name",
            self.staff.patch(f"/users/{c['staff_id']}/", json={"first_name": "Smoke"}),
            200,
            test=("first_name saved", lambda b: b["first_name"] == "Smoke"),
        )
        self.check(
            "1.self_cannot_change_role",
            self.staff.patch(
                f"/users/{c['staff_id']}/", json={"role": self.sup.user["role"]}
            ),
            (200, 400, 403),
            test=("role unchanged", lambda b: b["role"] == c["staff_role"]),
        )
        me = self.staff.get("/users/me/")
        self.ok(
            "1.role_still_staff",
            me.body.get("role") == c["staff_role"],
            "staff role after the attempt",
            str(me.body.get("role")),
        )
        self.staff.patch(f"/users/{c['staff_id']}/", json={"site": "remote"})
        me = self.staff.get("/users/me/")
        self.ok(
            "1.self_cannot_change_site",
            me.body.get("site") == "studio",
            "site still studio",
            str(me.body.get("site")),
        )
        self.check(
            "1.staff_edit_other",
            self.staff.patch(f"/users/{c['sup_id']}/", json={"first_name": "x"}),
            403,
        )
        self.check(
            "1.staff_create_user",
            self.staff.post(
                "/users/",
                json={
                    "username": self.n("u"),
                    "email": f"{self.n('u')}@smoke.local",
                    "role": c["staff_role"],
                },
            ),
            403,
        )
        uname = self.n("smk_remote_")
        r = self.admin.post(
            "/users/",
            json={
                "username": uname,
                "email": f"{uname}@smoke.local",
                "role": c["staff_role"],
                "password": "smoke-pw-" + self.sfx,
            },
        )
        if self.check("1.admin_create_user", r, 201):
            c["remote_id"], c["remote_name"] = r.id, uname
            self.cleanup.append(("deactivate", r.id))
            self.check(
                "1.admin_sets_site",
                self.admin.patch(f"/users/{r.id}/", json={"site": "remote"}),
                200,
                test=("site remote", lambda b: b["site"] == "remote"),
            )
            self.check(
                "1.admin_changes_role",
                self.admin.patch(
                    f"/users/{r.id}/", json={"role": self.sup.user["role"]}
                ),
                200,
                test=("role changed", lambda b: b["role"] == self.sup.user["role"]),
            )
            self.admin.patch(f"/users/{r.id}/", json={"role": c["staff_role"]})
            self.check(
                "1.staff_set_password",
                self.staff.post(f"/users/{r.id}/set_password/", json={"password": "x"}),
                403,
            )
            self.check(
                "1.admin_set_password_missing",
                self.admin.post(f"/users/{r.id}/set_password/", json={}),
                400,
            )
            self.check(
                "1.staff_deactivate", self.staff.post(f"/users/{r.id}/deactivate/"), 403
            )
        else:
            for n in (
                "admin_sets_site",
                "admin_changes_role",
                "staff_set_password",
                "admin_set_password_missing",
                "staff_deactivate",
            ):
                self.skip(f"1.{n}", "no user created")

    def s2(self):
        c = self.ctx
        if not c.get("dept"):
            self.skip(
                "2.tasktype_admin_create",
                "smoke_staff has no department; run seed_smoke",
            )
        else:
            self.check(
                "2.tasktype_admin_create",
                self.b_tasktype(),
                201,
                test=("short_name as sent", lambda b: b["short_name"] == self.n("st")),
            )
            self.check(
                "2.tasktype_staff_create",
                self.staff.post(
                    "/tasktypes/",
                    json={
                        "name": "x",
                        "short_name": self.n("sz"),
                        "color": "#000000",
                        "department": c["dept"],
                        "dcc_tool": "m",
                        "type": "production",
                        "rank": 1,
                    },
                ),
                403,
            )
        self.check("2.tasktype_client_read", self.client.get("/tasktypes/"), 200)
        self.check("2.status_admin_create_wip", self.b_status("st_wip", False), 201)
        self.check(
            "2.status_admin_create_client",
            self.b_status("st_cli", True),
            201,
            test=("is_client_allowed true", lambda b: b["is_client_allowed"] is True),
        )
        self.check(
            "2.status_staff_create",
            self.staff.post(
                "/taskstatuses/",
                json={
                    "name": "x",
                    "short_name": "x",
                    "color": "#000000",
                    "priority": 1,
                },
            ),
            403,
        )
        self.check("2.status_client_read", self.client.get("/taskstatuses/"), 200)
        self.check("2.priority_admin_create", self.b_priority(), 201)
        self.check("2.priority_staff_read", self.staff.get("/prioritylevels/"), 200)
        self.check(
            "2.priority_staff_create",
            self.staff.post(
                "/prioritylevels/", json={"name": "x", "rank": 1, "color": "#000000"}
            ),
            403,
        )
        self.check("2.priority_client_read", self.client.get("/prioritylevels/"), 403)
        if c.get("asset_type"):
            self.ok(
                "2.asset_type_available",
                True,
                "an asset type via the seed asset (no /assettypes/ route exists)",
            )
        else:
            self.skip("2.asset_type_available", "seed asset not found; run seed_smoke")
        for key in self.FTYPES:
            r = self.b_ftype(key)
            self.check(
                f"2.filetype_create_{key}",
                r,
                201,
                test=(
                    "extensions as sent",
                    lambda b, k=key: b["extensions"] == self.FTYPES[k][1],
                ),
            )
        self.check(
            "2.filetype_staff_read",
            self.staff.get("/filetypes/"),
            200,
            test=(
                "extensions listed",
                lambda b: all(
                    "extensions" in f for f in (b["results"] if "results" in b else b)
                ),
            ),
        )
        self.check(
            "2.filetype_staff_create",
            self.staff.post(
                "/filetypes/",
                json={"name": self.n("zz"), "extensions": ["zz"], "package": False},
            ),
            403,
        )
        self.check("2.filetype_client_read", self.client.get("/filetypes/"), 403)

    def s3(self):
        c = self.ctx
        code = self.n("smk")
        body = {
            "name": f"Smoke {self.sfx}",
            "production_type": "film",
            "status": "active",
        }
        r = self.admin.post("/projects/", json={**body, "code": code})
        ok = self.check(
            "3.create_default_root_dir",
            r,
            201,
            test=("root_dir == code", lambda b: b["root_dir"] == code),
        )
        for label, bad in (
            ("absolute", "/abs/path"),
            ("dotdot", "../escape"),
            ("drive", "C:\\data"),
            ("drive_slash", "C:/data"),
        ):
            self.check(
                f"3.root_dir_{label}_400",
                self.admin.post(
                    "/projects/", json={**body, "code": self.n("bad"), "root_dir": bad}
                ),
                400,
            )
        self.check(
            "3.staff_cannot_create",
            self.staff.post("/projects/", json={**body, "code": self.n("stf")}),
            403,
        )
        if not ok:
            for n in (
                "root_dir_immutable",
                "team_add",
                "team_staff_read",
                "team_remove",
                "clients_attach",
                "store_wip_toggle",
            ):
                self.skip(f"3.{n}", "project creation failed")
            return
        pid = r.id
        c["tmp_project"] = pid
        self.cleanup.append(("project", pid))
        self.check(
            "3.root_dir_immutable",
            self.admin.patch(f"/projects/{pid}/", json={"root_dir": "elsewhere"}),
            200,
            test=("root_dir unchanged", lambda b: b["root_dir"] == code),
        )
        self.check(
            "3.team_add",
            self.admin.post(
                f"/projects/{pid}/team/", json={"user_id": c["outsider_id"]}
            ),
            200,
            test=(
                "outsider in the team",
                lambda b: any(u["id"] == c["outsider_id"] for u in b),
            ),
        )
        self.check(
            "3.team_staff_member_reads_team (CLAUDE.md: staff)",
            self.staff.get(f"/projects/{c['proj']}/team/"),
            200,
        )
        self.check(
            "3.team_staff_cannot_add",
            self.staff.post(
                f"/projects/{c['proj']}/team/", json={"user_id": c["outsider_id"]}
            ),
            403,
        )
        self.check(
            "3.team_remove",
            self.admin.delete(f"/projects/{pid}/team/{c['outsider_id']}/"),
            204,
        )
        self.check(
            "3.team_removed_user_loses_access",
            self.outsider.get(f"/projects/{pid}/"),
            404,
        )
        self.check(
            "3.store_wip_toggle_off",
            self.admin.patch(f"/projects/{pid}/", json={"store_wip": False}),
            200,
            test=("store_wip false", lambda b: b["store_wip"] is False),
        )
        self.check(
            "3.store_wip_toggle_on",
            self.admin.patch(f"/projects/{pid}/", json={"store_wip": True}),
            200,
            test=("store_wip true", lambda b: b["store_wip"] is True),
        )
        self.check(
            "3.client_reads_own_project",
            self.client.get(f"/projects/{c['proj']}/"),
            200,
            test=(
                "no root_dir/team for clients",
                lambda b: "root_dir" not in b and "team" not in b,
            ),
        )
        self.check(
            "3.client_cannot_see_other_project",
            self.client.get(f"/projects/{pid}/"),
            404,
        )

    def s4(self):
        c = self.ctx
        if not c.get("ep"):
            r = self.b_cut("ep", "episode", self.n("ep"))
        else:
            r = self.sup.get(f"/cutunits/{c['ep']}/")
        self.check("4.episode_create", r, (200, 201))
        self.check(
            "4.sequence_create",
            (
                self.b_cut("seq", "sequence", self.n("sq"), "ep")
                if not c.get("seq")
                else self.sup.get(f"/cutunits/{c['seq']}/")
            ),
            (200, 201),
        )
        shot_name = self.n("sh")
        r = (
            self.b_cut("shot_pt", "shot", shot_name, "seq", upper=True)
            if not c.get("shot_pt")
            else self.sup.get(f"/cutunits/{c['shot_pt']}/")
        )
        self.check(
            "4.shot_name_lowercased",
            r,
            (200, 201),
            test=(f"name '{shot_name}'", lambda b: b["name"] == shot_name),
        )
        (
            self.b_cut("shot_t", "shot", self.n("sx"), "ep")
            if not c.get("shot_t")
            else None
        )
        (
            self.b_cut("shot_tc", "shot", self.n("sy"), "ep")
            if not c.get("shot_tc")
            else None
        )
        if not self.need("4.rest", "ep", "seq", "shot_pt"):
            return
        P = c["proj"]
        mk = lambda name, type_, parent=None: self.sup.post(
            "/cutunits/",
            json={
                "project": P,
                "name": name,
                "type": type_,
                **({"parent": parent} if parent else {}),
            },
        )
        self.check("4.reserved_name_con", mk("con", "shot"), 400)
        self.check(
            "4.sequence_under_shot", mk(self.n("bq"), "sequence", c["shot_pt"]), 400
        )
        self.check("4.episode_with_parent", mk(self.n("be"), "episode", c["ep"]), 400)
        self.check("4.shot_under_shot", mk(self.n("bs"), "shot", c["shot_pt"]), 400)
        self.check("4.bad_chars", mk("bad name!", "shot"), 400)
        other = c.get("tmp_project")
        if other:
            foreign = self.sup.post(
                "/cutunits/",
                json={
                    "project": other,
                    "name": self.n("fp"),
                    "type": "shot",
                    "parent": c["ep"],
                },
            )
            self.check("4.parent_from_other_project", foreign, 400)
        self.check(
            "4.staff_cannot_create",
            self.staff.post(
                "/cutunits/",
                json={"project": P, "name": self.n("nope"), "type": "shot"},
            ),
            403,
        )
        by_type = self.staff.get(
            "/cutunits/", params={"project": P, "type": "shot", "page_size": 200}
        )
        self.check(
            "4.filter_type",
            by_type,
            200,
            test=(
                "only shots, at least the 3 made here",
                lambda b: all(x["type"] == "shot" for x in b["results"])
                and len(b["results"]) >= 3,
            ),
        )
        by_parent = self.staff.get("/cutunits/", params={"parent": c["ep"]})
        self.check(
            "4.filter_parent",
            by_parent,
            200,
            test=(
                "exactly the children of the episode",
                lambda b: {x["id"] for x in b["results"]}
                >= {c["seq"], c.get("shot_t"), c.get("shot_tc")} - {None}
                and all(x["parent"] == c["ep"] for x in b["results"]),
            ),
        )
        self.check(
            "4.filter_project",
            self.staff.get("/cutunits/", params={"project": P, "page_size": 200}),
            200,
            test=(
                "only this project",
                lambda b: all(x["project"] == P for x in b["results"]),
            ),
        )
        self.check(
            "4.client_reads_cutunits (CLAUDE.md: any)",
            self.client.get("/cutunits/", params={"project": P}),
            200,
        )

    def s5(self):
        c = self.ctx
        if not self.need("5.assets", "asset_type"):
            return
        P, T = c["proj"], c["asset_type"]
        name = self.n("bush")
        a1 = self.sup.post("/assets/", json={"project": P, "name": name, "type": T})
        self.check(
            "5.first_asset_sequence_1",
            a1,
            201,
            test=("sequence 1", lambda b: b["sequence"] == 1),
        )
        a2 = self.sup.post(
            "/assets/", json={"project": P, "name": name.upper(), "type": T}
        )
        self.check(
            "5.same_name_sequence_2",
            a2,
            201,
            test=(
                "sequence 2, name lowercased",
                lambda b: b["sequence"] == 2 and b["name"] == name,
            ),
        )
        self.check(
            "5.staff_cannot_create_asset",
            self.staff.post(
                "/assets/", json={"project": P, "name": self.n("no"), "type": T}
            ),
            403,
        )
        if a1.status == 201:
            c["asset1"] = a1.id
            self.cleanup.append(("asset", a1.id))
            v1 = self.sup.post("/variations/", json={"head": a1.id})
            self.check(
                "5.variation_number_1",
                v1,
                201,
                test=("number 1", lambda b: b["number"] == 1),
            )
            v2 = self.sup.post("/variations/", json={"head": a1.id, "name": "damaged"})
            self.check(
                "5.variation_number_2",
                v2,
                201,
                test=("number 2", lambda b: b["number"] == 2),
            )
            if v1.status == 201:
                c["variation1"] = v1.id
            self.check(
                "5.staff_cannot_create_variation",
                self.staff.post("/variations/", json={"head": a1.id}),
                403,
            )
            self.check(
                "5.filter_variation_by_asset",
                self.staff.get("/variations/", params={"asset": a1.id}),
                200,
                test=("two variations", lambda b: len(b["results"]) == 2),
            )
            self.check(
                "5.client_reads_assets (CLAUDE.md: any)",
                self.client.get("/assets/", params={"project": P}),
                200,
            )
        else:
            for n in (
                "variation_number_1",
                "variation_number_2",
                "staff_cannot_create_variation",
                "filter_variation_by_asset",
                "client_reads_assets",
            ):
                self.skip(f"5.{n}", "asset creation failed")
        if a2.status == 201:
            self.cleanup.append(("asset", a2.id))

    def s6(self):
        c = self.ctx
        if not self.ens(
            "tasktype",
            "st_wip",
            "st_cli",
            "prio",
            "ep",
            "ft_scene",
            "ft_cache",
            "ft_image",
            "ft_blob",
        ):
            self.skip(
                "6.tasks", "lookup or cut unit fixtures are missing (sections 2 and 4)"
            )
            return
        self.check(
            "6.staff_cannot_create",
            self.staff.post(
                "/tasks/",
                json={
                    "type": c["tasktype"],
                    "cut_unit": c["shot_t"],
                    "status": c["st_wip"],
                    "priority": c["prio"],
                },
            ),
            403,
        )
        self.check(
            "6.create_task_pt", self.b_task("task_pt", "cut_unit", "shot_pt"), 201
        )
        self.check("6.create_task_t", self.b_task("task_t", "cut_unit", "shot_t"), 201)
        self.check(
            "6.create_task_client_visible",
            self.b_task("task_tc", "cut_unit", "shot_tc", "st_cli"),
            201,
        )
        self.check(
            "6.both_parents_400",
            self.sup.post(
                "/tasks/",
                json={
                    "type": c["tasktype"],
                    "cut_unit": c["shot_t"],
                    "asset_variation": c.get("variation1") or c["shot_t"],
                    "status": c["st_wip"],
                    "priority": c["prio"],
                },
            ),
            400,
        )
        self.check(
            "6.no_parent_400",
            self.sup.post(
                "/tasks/",
                json={
                    "type": c["tasktype"],
                    "status": c["st_wip"],
                    "priority": c["prio"],
                },
            ),
            400,
        )
        if c.get("variation1"):
            self.check(
                "6.create_task_on_variation",
                self.b_task("task_var", "asset_variation", "variation1"),
                201,
            )
        if not self.need("6.rest", "task_t"):
            return
        T = c["task_t"]
        self.check(
            "6.assign_staff_denied",
            self.staff.post(f"/tasks/{T}/assign/", json={"add": [c["staff_id"]]}),
            403,
        )
        self.check(
            "6.assign",
            self.sup.post(f"/tasks/{T}/assign/", json={"add": [c["staff_id"]]}),
            200,
            test=("staff user assigned", lambda b: c["staff_id"] in b["assignee"]),
        )
        self.check(
            "6.unassign",
            self.sup.post(f"/tasks/{T}/assign/", json={"remove": [c["staff_id"]]}),
            200,
            test=("assignee empty", lambda b: b["assignee"] == []),
        )
        self.check(
            "6.watch_self_on",
            self.staff.post(f"/tasks/{T}/watch/", json={}),
            200,
            test=("watching true", lambda b: b["watching"] is True),
        )
        self.check(
            "6.watch_self_off",
            self.staff.post(f"/tasks/{T}/watch/", json={}),
            200,
            test=("watching false", lambda b: b["watching"] is False),
        )
        self.check(
            "6.watch_bulk_staff_denied",
            self.staff.post(f"/tasks/{T}/watch/", json={"add": [c["sup_id"]]}),
            403,
        )
        self.check(
            "6.watch_bulk_supervisor",
            self.sup.post(f"/tasks/{T}/watch/", json={"add": [c["sup_id"]]}),
            200,
            test=("supervisor watching", lambda b: c["sup_id"] in b["watcher"]),
        )
        ck = self.staff.post(
            "/checklist/", json={"task": T, "description": "smoke item"}
        )
        self.check("6.checklist_create", ck, 201)
        if ck.status == 201:
            self.check(
                "6.checklist_tick",
                self.staff.patch(f"/checklist/{ck.id}/", json={"is_active": False}),
                200,
                test=("is_active false", lambda b: b["is_active"] is False),
            )
            self.cleanup.append(("checklist", ck.id))
        # generate-path
        v = self.staff.post("/versions/", json={"task": T})
        cm = self.staff.post("/commits/", json={"task": T, "message": "paths"})
        if v.status != 201 or cm.status != 201:
            self.skip(
                "6.generate_path", "could not reserve a version/commit on the task"
            )
            return
        gp = lambda **kw: self.staff.post(f"/tasks/{T}/generate-path/", json=kw)
        ex = self.n("rig")
        r = gp(role="publish", version_id=v.id, file_type="ma")
        self.check(
            "6.path_publish",
            r,
            200,
            test=(
                "name/directory/path with 'pub'",
                lambda b: all(k in b for k in ("name", "directory", "path"))
                and "pub" in b["path"]
                and b["path"].endswith(b["name"]),
            ),
        )
        self.check(
            "6.path_publish_needs_version", gp(role="publish", file_type="ma"), 404
        )
        self.check(
            "6.path_export",
            gp(role="export", export_name=ex, file_type="abc"),
            200,
            test=(
                f"path under pub/export/{ex}",
                lambda b: f"pub/export/{ex}" in b["path"],
            ),
        )
        self.check(
            "6.path_wip",
            gp(role="wip", commit_id=cm.id, file_type="ma"),
            200,
            test=("'wip' in the path", lambda b: "wip" in b["path"]),
        )
        self.check("6.path_wip_needs_commit", gp(role="wip", file_type="ma"), 400)
        self.check(
            "6.path_preview",
            gp(role="preview", commit_id=cm.id, file_type="png"),
            200,
            test=("'prv' in the path", lambda b: "prv" in b["path"]),
        )
        self.check(
            "6.path_resource",
            gp(role="resource", suffix="ref", file_type="png"),
            200,
            test=("'res' in the path", lambda b: "res" in b["path"]),
        )
        self.check(
            "6.path_master_400", gp(role="master", version_id=v.id, file_type="ma"), 400
        )
        self.check(
            "6.path_bad_platform_400",
            gp(role="export", export_name=ex, file_type="abc", platform="amiga"),
            400,
        )
        w = gp(role="export", export_name=ex, file_type="abc", platform="windows")
        self.check(
            "6.path_windows_absolute",
            w,
            200,
            test=(
                "backslash absolute_path ending with the file name",
                lambda b: "\\" in b["absolute_path"]
                and "/" not in b["absolute_path"]
                and b["absolute_path"].endswith(b["name"]),
            ),
        )
        self.check(
            "6.path_linux_absolute",
            gp(role="export", export_name=ex, file_type="abc", platform="linux"),
            200,
            test=("absolute_path with '/'", lambda b: "/" in b["absolute_path"]),
        )
        self.check(
            "6.method_http_without_share_ok",
            gp(role="export", export_name=ex, file_type="abc", platform="windows"),
            200,
            test=("method http", lambda b: b["method"] == "http"),
        )
        self.check(
            "6.method_direct_with_share_ok",
            gp(
                role="export",
                export_name=ex,
                file_type="abc",
                platform="windows",
                share_ok=True,
            ),
            200,
            test=("method direct for a studio user", lambda b: b["method"] == "direct"),
        )
        self.check(
            "6.method_http_without_platform",
            gp(role="export", export_name=ex, file_type="abc", share_ok=True),
            200,
            test=("method http", lambda b: b["method"] == "http"),
        )
        self.check(
            "6.client_cannot_generate",
            self.client.post(
                f"/tasks/{T}/generate-path/",
                json={"role": "export", "export_name": ex, "file_type": "abc"},
            ),
            (403, 404),
        )

    def s7(self):
        c = self.ctx
        if not self.ens("task_pt", "ft_scene", "ft_image", "ft_blob"):
            self.skip("7.commits", "task or file type fixtures are missing")
            return
        T = c["task_pt"]
        self.check(
            "7.client_cannot_reserve",
            self.client.post("/commits/", json={"task": T}),
            403,
        )
        cm = self.staff.post("/commits/", json={"task": T, "message": "first"})
        if not self.check(
            "7.reserve",
            cm,
            201,
            test=(
                "number 1, author is staff",
                lambda b: b["number"] == 1 and b["person"] == c["staff_id"],
            ),
        ):
            return
        c["commit1"] = cm.id
        scene = rb()
        w = self.upload(
            self.staff,
            "wip",
            "scene.ma",
            scene,
            commit_id=cm.id,
            file_type_name=c["ft_scene"],
        )
        if self.check(
            "7.wip_upload",
            w,
            201,
            test=(
                "role wip, uploaded",
                lambda b: b["role"] == "wip" and b["upload_status"] == "uploaded",
            ),
        ):
            c["wip1"] = w.id
            self.wait_copy(w.id)
            again = self.upload(
                self.staff,
                "wip",
                "scene.ma",
                scene,
                commit_id=cm.id,
                file_type_name=c["ft_scene"],
            )
            self.check(
                "7.wip_same_bytes_returns_existing",
                again,
                200,
                test=("same file id", lambda b: b["id"] == w.id),
            )
            # same path, different bytes: the path rule fires; a second wip at another path (suffix): the one-wip rule
            self.check(
                "7.wip_same_path_new_bytes_409",
                self.upload(
                    self.staff,
                    "wip",
                    "scene.ma",
                    rb(),
                    commit_id=cm.id,
                    file_type_name=c["ft_scene"],
                ),
                409,
                "path_conflict",
            )
            self.check(
                "7.second_wip_409",
                self.upload(
                    self.staff,
                    "wip",
                    "scene.ma",
                    rb(),
                    commit_id=cm.id,
                    file_type_name=c["ft_scene"],
                    suffix=self.n("alt"),
                ),
                409,
                "wip_exists",
            )
        else:
            self.skip("7.wip_same_bytes_returns_existing", "wip upload failed")
            self.skip("7.second_wip_409", "wip upload failed")
            self.skip("7.wip_same_path_new_bytes_409", "wip upload failed")
        pv = self.upload(
            self.staff,
            "preview",
            "prv.png",
            rb(),
            commit_id=cm.id,
            file_type_name=c["ft_image"],
        )
        if self.check(
            "7.preview_upload",
            pv,
            201,
            test=("role preview", lambda b: b["role"] == "preview"),
        ):
            c["prev1"] = pv.id
        ver = self.staff.post("/versions/", json={"task": T})
        if ver.status == 201:
            c["version_spare"] = ver.id
            self.check(
                "7.preview_with_version_id_400",
                self.upload(
                    self.staff,
                    "preview",
                    "prv2.png",
                    rb(),
                    version_id=ver.id,
                    file_type_name=c["ft_image"],
                ),
                400,
            )
        else:
            self.skip("7.preview_with_version_id_400", "no spare version")
        self.check(
            "7.commit_shows_files",
            self.staff.get(f"/commits/{cm.id}/"),
            200,
            test=(
                "wip and preview linked",
                lambda b: {c.get("wip1"), c.get("prev1")} <= set(b["files"]),
            ),
        )
        # store_wip off
        c2 = self.staff.post("/commits/", json={"task": T, "message": "wip disabled"})
        off = self.admin.patch(f"/projects/{c['proj']}/", json={"store_wip": False})
        try:
            if c2.status == 201 and off.status == 200:
                self.check(
                    "7.store_wip_off_wip_400",
                    self.upload(
                        self.staff,
                        "wip",
                        "scene.ma",
                        rb(),
                        commit_id=c2.id,
                        file_type_name=c["ft_scene"],
                    ),
                    400,
                    "wip_storage_disabled",
                )
            else:
                self.skip(
                    "7.store_wip_off_wip_400",
                    "could not set up (second commit / project PATCH)",
                )
        finally:
            self.admin.patch(f"/projects/{c['proj']}/", json={"store_wip": True})
        self.check(
            "7.edit_by_author",
            self.staff.patch(f"/commits/{cm.id}/", json={"message": "edited"}),
            200,
            test=("message edited", lambda b: b["message"] == "edited"),
        )
        self.check(
            "7.edit_by_supervisor_403",
            self.sup.patch(f"/commits/{cm.id}/", json={"message": "hijack"}),
            403,
        )
        self.check(
            "7.delete_with_files_409",
            self.staff.delete(f"/commits/{cm.id}/"),
            409,
            "commit_has_files",
        )
        if c2.status == 201:
            self.check(
                "7.delete_empty_commit_by_supervisor",
                self.sup.delete(f"/commits/{c2.id}/"),
                204,
            )
        else:
            self.skip("7.delete_empty_commit_by_supervisor", "no empty commit")

    def s8(self):
        c = self.ctx
        if not self.ens("task_pt", "commit1", "ft_scene") or not self.need(
            "8.flow", "wip1", "prev1"
        ):
            return
        T, C1, W = c["task_pt"], c["commit1"], c["wip1"]
        key = f"smoke-{self.sfx}"
        r1 = self.staff.post(
            "/versions/", json={"task": T}, headers={"Idempotency-Key": key}
        )
        if not self.check(
            "8.reserve_v1",
            r1,
            201,
            test=("version number is a positive int", lambda b: b["version"] >= 1),
        ):
            return
        V1 = r1.id
        rep = self.staff.post(
            "/versions/", json={"task": T}, headers={"Idempotency-Key": key}
        )
        self.check(
            "8.idempotent_replay_same_version",
            rep,
            (200, 201),
            test=("same id as the first", lambda b: b["id"] == V1),
        )
        pub1 = rb()
        up = self.upload(
            self.staff,
            "publish",
            "pub.ma",
            pub1,
            version_id=V1,
            file_type_name=c["ft_scene"],
        )
        if not self.check(
            "8.publish_upload",
            up,
            201,
            test=("role publish", lambda b: b["role"] == "publish"),
        ):
            return
        F1 = up.id
        self.check(
            "8.publish_same_path_new_bytes_409",
            self.upload(
                self.staff,
                "publish",
                "pub.ma",
                rb(),
                version_id=V1,
                file_type_name=c["ft_scene"],
            ),
            409,
            "path_conflict",
        )
        self.check(
            "8.second_publish_409",
            self.upload(
                self.staff,
                "publish",
                "pub.ma",
                rb(),
                version_id=V1,
                file_type_name=c["ft_scene"],
                suffix=self.n("alt"),
            ),
            409,
            "publish_exists",
        )
        self.check(
            "8.dedup_same_bytes_200",
            self.upload(
                self.staff,
                "publish",
                "pub.ma",
                pub1,
                version_id=V1,
                file_type_name=c["ft_scene"],
            ),
            200,
            test=("same file id", lambda b: b["id"] == F1),
        )
        ready = self.wait_copy(F1)
        self.ok(
            "8.copy_successful",
            ready,
            "save_status copy_successful within 15s",
            "" if ready else "not copied",
        )
        fin = lambda body: self.staff.post(f"/tasks/{T}/publish/", json=body)
        self.check(
            "8.finalize_unknown_files",
            fin({"version_id": V1, "file_ids": [str(uuid.uuid4())]}),
            400,
            "unknown_files",
        )
        self.check(
            "8.finalize_invalid_commit",
            fin({"version_id": V1, "file_ids": [F1], "commit_id": "not-a-uuid"}),
            400,
            "invalid_commit",
        )
        self.check(
            "8.finalize_files_not_ready",
            fin({"version_id": V1, "file_ids": []}),
            409,
            "files_not_ready",
        )
        done = fin({"version_id": V1, "file_ids": [F1], "commit_id": C1})
        if self.check(
            "8.finalize_with_commit",
            done,
            200,
            test=(
                "publish_status complete",
                lambda b: b["publish_status"] == "complete",
            ),
        ):
            self.check(
                "8.commit_version_set",
                self.staff.get(f"/commits/{C1}/"),
                200,
                test=("commit.version is the version", lambda b: b["version"] == V1),
            )
            self.check(
                "8.previews_linked",
                self.staff.get(f"/versions/{V1}/files/"),
                200,
                test=(
                    "version files include the preview",
                    lambda b: c["prev1"] in [f["id"] for f in b],
                ),
            )
            self.check(
                "8.publish_source_set_to_wip",
                self.staff.get(f"/files/{F1}/"),
                200,
                test=("source is the commit's wip file", lambda b: b["source"] == W),
            )
        else:
            for n in (
                "commit_version_set",
                "previews_linked",
                "publish_source_set_to_wip",
            ):
                self.skip(f"8.{n}", "finalize failed")
        m = self.admin.get("/files/", params={"task": T, "role": "master"})
        self.check(
            "8.master_created",
            m,
            200,
            test=(
                "one master whose source is the publish file",
                lambda b: len(b["results"]) == 1 and b["results"][0]["source"] == F1,
            ),
        )
        master_id = m.rows()[0]["id"] if m.rows() else None
        # v2
        r2 = self.staff.post("/versions/", json={"task": T})
        self.check(
            "8.reserve_v2",
            r2,
            201,
            test=(
                "next version number",
                lambda b: b["version"] == r1.body["version"] + 1,
            ),
        )
        if r2.status != 201:
            return
        V2 = r2.id
        pub2 = rb()
        up2 = self.upload(
            self.staff,
            "publish",
            "pub.ma",
            pub2,
            version_id=V2,
            file_type_name=c["ft_scene"],
            source_file_id=W,
        )
        if not self.check("8.publish_v2_upload_with_source", up2, 201):
            return
        F2 = up2.id
        self.wait_copy(F2)
        self.check(
            "8.finalize_commit_linked",
            fin({"version_id": V2, "file_ids": [F2], "commit_id": C1}),
            409,
            "commit_linked",
        )
        self.check(
            "8.finalize_v2",
            fin({"version_id": V2, "file_ids": [F2]}),
            200,
            test=("complete", lambda b: b["publish_status"] == "complete"),
        )
        m2 = self.admin.get("/files/", params={"task": T, "role": "master"})
        self.check(
            "8.master_moves_to_v2",
            m2,
            200,
            test=(
                "same master row, source now v2's publish, new hash",
                lambda b: len(b["results"]) == 1
                and b["results"][0]["id"] == master_id
                and b["results"][0]["source"] == F2
                and b["results"][0]["hash"] == sha(pub2),
            ),
        )
        self.check(
            "8.rollback_staff_403",
            self.staff.post(f"/tasks/{T}/master/", json={"version_id": V1}),
            403,
        )
        self.check(
            "8.rollback_supervisor",
            self.sup.post(f"/tasks/{T}/master/", json={"version_id": V1}),
            200,
            test=("master source is v1's publish", lambda b: b["source"] == F1),
        )
        r3 = self.staff.post("/versions/", json={"task": T})
        if r3.status == 201:
            self.check(
                "8.rollback_incomplete_409",
                self.sup.post(f"/tasks/{T}/master/", json={"version_id": r3.id}),
                409,
                "version_not_ready",
            )
        else:
            self.skip("8.rollback_incomplete_409", "could not reserve v3")
        self.check(
            "8.versions_newest_first",
            self.staff.get("/versions/", params={"task": T}),
            200,
            test=(
                "descending version numbers",
                lambda b: [v["version"] for v in b["results"]]
                == sorted((v["version"] for v in b["results"]), reverse=True),
            ),
        )
        self.ctx.update(pub1=F1, pub2=F2, version1=V1, version2=V2)

    def s9(self):
        c = self.ctx
        if not self.ens("task_t", "ft_cache", "ft_image"):
            self.skip("9.exports", "task or file type fixtures are missing")
            return
        T = c["task_t"]
        name = self.n("rig")
        b1 = rb()
        up = lambda content: self.upload(
            self.staff,
            "export",
            "rig.abc",
            content,
            task_id=T,
            export_name=name,
            file_type_name=c["ft_cache"],
        )
        r = up(b1)
        if self.check(
            "9.single_create",
            r,
            201,
            test=("role export", lambda b: b["role"] == "export"),
        ):
            eid = r.id
            b2 = rb()
            self.check(
                "9.re_export_new_bytes",
                up(b2),
                200,
                test=(
                    "same id, new hash",
                    lambda b: b["id"] == eid and b["hash"] == sha(b2),
                ),
            )
            self.check(
                "9.re_export_same_bytes",
                up(b2),
                200,
                test=(
                    "same id, same hash",
                    lambda b: b["id"] == eid and b["hash"] == sha(b2),
                ),
            )
        # bundle
        bn = self.n("bun")
        content = {"a.png": rb(), "b.png": rb(), "c.png": rb()}
        blobs = {}

        def stage(data):
            r = self.staff.post(
                "/files/staging/",
                data={"hash": sha(data)},
                files={"file": ("blob", data)},
            )
            if r.status == 201:
                self.staging_keys.append(r.body["staging_key"])
            return r

        def manifest(items):
            return [
                {"name": n, "size": len(d), "hash": sha(d)} for n, d in items.items()
            ]

        def register(items, keys, **extra):
            return self.staff.post(
                "/files/register/",
                json={
                    "kind": "bundle",
                    "role": "export",
                    "task_id": T,
                    "export_name": bn,
                    "file_type_name": c["ft_image"],
                    "manifest": manifest(items),
                    "staging_keys": keys,
                    **extra,
                },
            )

        keys = {}
        for n, d in content.items():
            s = stage(d)
            if n == "a.png":
                self.check(
                    "9.staging_blob",
                    s,
                    201,
                    test=(
                        "staging_key, size, hash",
                        lambda b, d=d: b["size"] == len(d)
                        and b["hash"] == sha(d)
                        and b["staging_key"],
                    ),
                )
            if s.status != 201:
                self.skip("9.bundle", "staging failed")
                return
            keys[n] = s.body["staging_key"]
        bad = self.staff.post(
            "/files/staging/", data={"hash": "0" * 64}, files={"file": ("blob", rb())}
        )
        self.check("9.staging_wrong_hash_409", bad, 409, "verification_failed")
        b = register(content, keys)
        if not self.check(
            "9.bundle_create",
            b,
            201,
            test=(
                "kind bundle, 3 members",
                lambda x: x["kind"] == "bundle" and len(x["manifest"]) == 3,
            ),
        ):
            return
        bid = b.id
        # change a, keep b, drop c, add d
        new = {"a.png": rb(), "b.png": content["b.png"], "d.png": rb()}
        k2 = {
            "a.png": stage(new["a.png"]).body.get("staging_key"),
            "d.png": stage(new["d.png"]).body.get("staging_key"),
        }
        ch = register(new, k2)
        self.check(
            "9.bundle_change_1_add_1_remove_1",
            ch,
            200,
            test=(
                "same row, members a,b,d, new hash",
                lambda x: x["id"] == bid
                and sorted(m["name"] for m in x["manifest"])
                == ["a.png", "b.png", "d.png"]
                and x["hash"] != b.body["hash"],
            ),
        )
        same = register(new, {})
        self.check(
            "9.bundle_identical_noop",
            same,
            200,
            test=(
                "same row and hash",
                lambda x: x["id"] == bid and x["hash"] == ch.body.get("hash"),
            ),
        )
        e = rb()
        ke = stage(e).body.get("staging_key")
        wrong = {
            **new,
            "e.png": rb(),
        }  # manifest claims different bytes than the staged blob
        badr = register(wrong, {"e.png": ke})
        self.check(
            "9.bundle_bad_hash_409_member",
            badr,
            409,
            "verification_failed",
            test=("names the member", lambda x: x.get("member") == "e.png"),
        )
        after = self.staff.get(f"/files/{bid}/")
        self.check(
            "9.bundle_unchanged_after_failure",
            after,
            200,
            test=("hash unchanged", lambda x: x["hash"] == ch.body.get("hash")),
        )
        conflict = self.upload(
            self.staff,
            "export",
            "x.png",
            rb(),
            task_id=T,
            export_name=bn,
            file_type_name=c["ft_image"],
        )
        self.check("9.single_vs_bundle_same_name_409", conflict, 409, "path_conflict")
        sn = self.n("sgl")
        single = self.upload(
            self.staff,
            "export",
            "s.png",
            rb(),
            task_id=T,
            export_name=sn,
            file_type_name=c["ft_image"],
        )
        if single.status == 201:
            self.check(
                "9.bundle_vs_single_same_name_409",
                self.staff.post(
                    "/files/register/",
                    json={
                        "kind": "bundle",
                        "role": "export",
                        "task_id": T,
                        "export_name": sn,
                        "file_type_name": c["ft_image"],
                        "manifest": manifest(content),
                        "staging_keys": keys,
                    },
                ),
                409,
                "path_conflict",
            )
        else:
            self.skip("9.bundle_vs_single_same_name_409", "single export failed")
        self.ctx["bundle"] = bid

    def s10(self):
        c = self.ctx
        if not self.ens("task_t", "ft_blob"):
            self.skip("10.resources", "fixtures missing")
            return
        T, sfx = c["task_t"], self.n("ref")
        data = rb()
        r = self.upload(
            self.staff,
            "resource",
            "ref.dat",
            data,
            task_id=T,
            suffix=sfx,
            file_type_name=c["ft_blob"],
        )
        self.check(
            "10.resource_create",
            r,
            201,
            test=(
                "role resource, suffix saved",
                lambda b: b["role"] == "resource" and b["suffix"] == sfx,
            ),
        )
        if r.status == 201:
            c["resource"] = r.id
            self.check(
                "10.resource_same_bytes",
                self.upload(
                    self.staff,
                    "resource",
                    "ref.dat",
                    data,
                    task_id=T,
                    suffix=sfx,
                    file_type_name=c["ft_blob"],
                ),
                200,
            )
            self.check(
                "10.resource_changed_409",
                self.upload(
                    self.staff,
                    "resource",
                    "ref.dat",
                    rb(),
                    task_id=T,
                    suffix=sfx,
                    file_type_name=c["ft_blob"],
                ),
                409,
                "path_conflict",
            )
        v = self.staff.post("/versions/", json={"task": T})
        if v.status == 201:
            self.check(
                "10.resource_with_version_400",
                self.upload(
                    self.staff,
                    "resource",
                    "ref.dat",
                    rb(),
                    task_id=T,
                    version_id=v.id,
                    suffix=self.n("rv"),
                    file_type_name=c["ft_blob"],
                ),
                400,
            )
        else:
            self.skip("10.resource_with_version_400", "no version")
        self.check(
            "10.resource_missing_suffix_400",
            self.upload(
                self.staff,
                "resource",
                "ref.dat",
                rb(),
                task_id=T,
                file_type_name=c["ft_blob"],
            ),
            400,
        )
        self.check(
            "10.resource_missing_task_400",
            self.upload(
                self.staff,
                "resource",
                "ref.dat",
                rb(),
                suffix=self.n("rt"),
                file_type_name=c["ft_blob"],
            ),
            400,
        )

    def s11(self):
        c = self.ctx
        r = self.staff.get("/storage/", params={"platform": "windows"})
        self.check(
            "11.storage_windows",
            r,
            200,
            test=(
                "root, probe_path, token",
                lambda b: all(b.get(k) for k in ("root", "probe_path", "token")),
            ),
        )
        if r.status == 200:
            again = self.staff.get("/storage/", params={"platform": "windows"})
            self.check(
                "11.probe_token_stable",
                again,
                200,
                test=("same token", lambda b: b["token"] == r.body["token"]),
            )
        self.check(
            "11.storage_bad_platform",
            self.staff.get("/storage/", params={"platform": "amiga"}),
            400,
        )
        self.check(
            "11.storage_client_denied",
            self.client.get("/storage/", params={"platform": "windows"}),
            403,
        )
        if self.ens("task_t", "ft_cache"):
            g = self.staff.post(
                f"/tasks/{c['task_t']}/generate-path/",
                json={
                    "role": "export",
                    "export_name": self.n("m"),
                    "file_type": "abc",
                    "platform": "windows",
                    "share_ok": False,
                },
            )
            self.check(
                "11.method_http_when_share_not_ok",
                g,
                200,
                test=("method http", lambda b: b["method"] == "http"),
            )
        remote = None
        if c.get("remote_name"):
            remote = Api(self.args.base, "remote", self.args.v)
            if remote.login(c["remote_name"], "smoke-pw-" + self.sfx).status != 200:
                remote = None
        if remote is None or not self.ens("task_t", "ft_image"):
            self.skip(
                "11.remote_register_tmp_names_403",
                "no remote-site user (section 1 creates one) or fixtures",
            )
        else:
            body = {
                "kind": "bundle",
                "role": "export",
                "task_id": c["task_t"],
                "export_name": self.n("rm"),
                "file_type_name": c["ft_image"],
                "manifest": [],
                "tmp_names": {},
            }
            self.check(
                "11.remote_register_tmp_names_403",
                remote.post("/files/register/", json=body),
                403,
                "remote_site",
            )
            single = {
                "role": "export",
                "task_id": c["task_t"],
                "export_name": self.n("rs"),
                "file_type_name": c["ft_image"],
                "tmp_name": "x.png." + "0" * 32 + ".tmp",
                "size": 1,
                "hash": "0" * 64,
            }
            self.check(
                "11.remote_register_single_403",
                remote.post("/files/register/", json=single),
                403,
                "remote_site",
            )
            # the remote user must be on the project to see the task; then the 403 gate is the only thing that could stop it
            self.admin.post(
                f"/projects/{c['proj']}/team/", json={"user_id": c["remote_id"]}
            )
            gate = remote.post(
                "/files/register/", json={**body, "tmp_names": None, "staging_keys": {}}
            )
            self.ok(
                "11.remote_staging_keys_passes_gate",
                gate.code != "remote_site" and gate.status in (200, 201, 400, 409),
                "past the remote_site gate (200/201/400/409)",
                f"{gate.status} {gate.code}",
            )
        root = self.args.share_root
        if not root:
            self.skip("11.direct_register", "no --share-root given")
            return
        if not self.need("11.direct_register", "task_t", "ft_cache"):
            return
        T, name = c["task_t"], self.n("dir")
        g = self.staff.post(
            f"/tasks/{T}/generate-path/",
            json={
                "role": "export",
                "export_name": name,
                "file_type": "abc",
                "platform": "linux",
                "share_ok": True,
            },
        )
        proj = self.admin.get(f"/projects/{c['proj']}/").body
        if g.status != 200 or "root_dir" not in proj:
            self.skip("11.direct_register", "generate-path or project read failed")
            return
        folder = os.path.join(
            root,
            *proj["root_dir"].split("/"),
            *os.path.dirname(g.body["path"]).split("/"),
        )
        if "tmp_dir" in g.body:  # staging mode: temp files sit flat in <root>/_staging
            folder = os.path.join(root, "_staging")
        os.makedirs(folder, exist_ok=True)

        def drop(content):
            tmp = f"{g.body['name']}.{uuid.uuid4().hex}.tmp"
            with open(os.path.join(folder, tmp), "wb") as fh:
                fh.write(content)
            return tmp

        data = rb(128)
        reg = lambda tmp, size, h: self.staff.post(
            "/files/register/",
            json={
                "role": "export",
                "task_id": T,
                "export_name": name,
                "file_type_name": c["ft_cache"],
                "tmp_name": tmp,
                "size": size,
                "hash": h,
            },
        )
        self.check(
            "11.direct_register_happy",
            reg(drop(data), len(data), sha(data)),
            201,
            test=(
                "uploaded and copied",
                lambda b: b["upload_status"] == "uploaded"
                and b["save_status"] == "copy_successful",
            ),
        )
        n2 = self.n("dsz")
        g2 = self.staff.post(
            f"/tasks/{T}/generate-path/",
            json={"role": "export", "export_name": n2, "file_type": "abc"},
        )
        data2 = rb(128)
        tmp = f"{g2.body['name']}.{uuid.uuid4().hex}.tmp"
        folder2 = (
            folder
            if "tmp_dir" in g.body
            else os.path.join(
                root,
                *proj["root_dir"].split("/"),
                *os.path.dirname(g2.body["path"]).split("/"),
            )
        )
        os.makedirs(folder2, exist_ok=True)
        with open(os.path.join(folder2, tmp), "wb") as fh:
            fh.write(data2)
        bad = self.staff.post(
            "/files/register/",
            json={
                "role": "export",
                "task_id": T,
                "export_name": n2,
                "file_type_name": c["ft_cache"],
                "tmp_name": tmp,
                "size": len(data2) + 1,
                "hash": sha(data2),
            },
        )
        self.check(
            "11.direct_register_size_mismatch",
            bad,
            409,
            "verification_failed",
            test=("reason size", lambda b: b["reason"] == "size"),
        )
        self.ok(
            "11.tmp_removed_after_failure",
            not os.path.exists(os.path.join(folder2, tmp)),
            "temp file deleted by the server",
        )
        try:  # the folder this script made for the failed registration
            os.rmdir(folder2)
        except OSError:
            pass

    def s12(self):
        c = self.ctx
        if not self.ens("task_t", "task_tc", "tc_pub"):
            self.skip("12.comments", "task fixtures missing")
            return
        T, TC = c["task_t"], c["task_tc"]
        r = self.staff.post("/comments/", json={"task": T, "text": "smoke comment"})
        if not self.check(
            "12.create",
            r,
            201,
            test=("author is staff", lambda b: b["author"] == c["staff_id"]),
        ):
            return
        cid = r.id
        self.cleanup.append(("comment", cid))
        rp = self.staff.post(f"/comments/{cid}/reply/", json={"text": "smoke reply"})
        self.check(
            "12.reply",
            rp,
            201,
            test=(
                "parent and thread are the root",
                lambda b: b["parent"] == cid and b["thread"] == cid,
            ),
        )
        self.check(
            "12.edit_by_author",
            self.staff.patch(f"/comments/{cid}/", json={"text": "edited"}),
            200,
            test=("text edited", lambda b: b["text"] == "edited"),
        )
        self.check(
            "12.edit_by_supervisor_403",
            self.sup.patch(f"/comments/{cid}/", json={"text": "hijack"}),
            403,
        )
        self.check(
            "12.edit_by_outsider_404",
            self.outsider.patch(f"/comments/{cid}/", json={"text": "x"}),
            404,
        )
        self.check("12.supervisor_deletes", self.sup.delete(f"/comments/{cid}/"), 204)
        # client visibility, on the client-visible task
        sc = self.staff.post("/comments/", json={"task": TC, "text": "staff only note"})
        cc = self.client.post("/comments/", json={"task": TC, "text": "client note"})
        self.check("12.client_creates_on_visible_task", cc, 201)
        self.check(
            "12.client_cannot_comment_on_hidden_task",
            self.client.post("/comments/", json={"task": T, "text": "x"}),
            400,
        )
        lst = self.client.get("/comments/", params={"task": TC})
        self.check(
            "12.client_sees_only_client_visible",
            lst,
            200,
            test=(
                "own comment yes, staff note no",
                lambda b: cc.id in [x["id"] for x in b["results"]]
                and (sc.id not in [x["id"] for x in b["results"]]),
            ),
        )
        if sc.status == 201:
            self.check(
                "12.client_cannot_open_staff_comment",
                self.client.get(f"/comments/{sc.id}/"),
                404,
            )
            self.cleanup.append(("comment", sc.id))
        if cc.status == 201:
            self.check(
                "12.client_edits_own",
                self.client.patch(f"/comments/{cc.id}/", json={"text": "client edit"}),
                200,
            )
            self.check(
                "12.client_cannot_delete",
                self.client.delete(f"/comments/{cc.id}/"),
                403,
            )
            self.cleanup.append(("comment", cc.id))

    def s13(self):
        c = self.ctx
        if not self.ens("task_t", "task_pt", "task_tc", "tc_pub", "commit1"):
            self.skip("13.access", "fixtures missing")
            return
        P, T, PT, TC = c["proj"], c["task_t"], c["task_pt"], c["task_tc"]
        pubfile = c.get("pub1") or c.get("wip1")
        self.check("13.outsider_project_404", self.outsider.get(f"/projects/{P}/"), 404)
        self.check("13.outsider_task_404", self.outsider.get(f"/tasks/{T}/"), 404)
        if pubfile:
            self.check(
                "13.outsider_file_404", self.outsider.get(f"/files/{pubfile}/"), 404
            )
        self.check(
            "13.outsider_commit_create_404",
            self.outsider.post("/commits/", json={"task": T}),
            404,
        )
        self.check(
            "13.outsider_version_create_404",
            self.outsider.post("/versions/", json={"task": T}),
            404,
        )
        self.check(
            "13.outsider_task_list_excludes",
            self.outsider.get("/tasks/", params={"page_size": 200}),
            200,
            test=(
                "none of this run's tasks",
                lambda b: not ({T, PT, TC} & {x["id"] for x in b["results"]}),
            ),
        )
        self.check("13.staff_sees_task", self.staff.get(f"/tasks/{T}/"), 200)
        ids = lambda b: {x["id"] for x in b["results"]}
        self.check(
            "13.client_task_list_only_allowed",
            self.client.get("/tasks/", params={"page_size": 200}),
            200,
            test=(
                "client-allowed task in, others out",
                lambda b: TC in ids(b) and not ({T, PT} & ids(b)),
            ),
        )
        self.check("13.client_hidden_task_404", self.client.get(f"/tasks/{T}/"), 404)
        self.check("13.client_allowed_task_200", self.client.get(f"/tasks/{TC}/"), 200)
        fl = self.client.get("/files/", params={"task": TC, "page_size": 200})
        self.check(
            "13.client_files_publish_master_only",
            fl,
            200,
            test=(
                "roles within publish/master, publish present",
                lambda b: b["results"]
                and {x["role"] for x in b["results"]} <= {"publish", "master"}
                and c["tc_pub"] in ids(b),
            ),
        )
        self.check("13.client_wip_404", self.client.get(f"/files/{c['tc_wip']}/"), 404)
        self.check(
            "13.client_source_hidden_for_wip_source",
            self.client.get(f"/files/{c['tc_pub']}/"),
            200,
            test=(
                "source null (it points at a wip file)",
                lambda b: b["source"] is None,
            ),
        )
        if c.get("tc_master"):
            self.check(
                "13.client_master_source_visible",
                self.client.get(f"/files/{c['tc_master']}/"),
                200,
                test=(
                    "source is the publish file",
                    lambda b: b["source"] == c["tc_pub"],
                ),
            )
        else:
            self.skip(
                "13.client_master_source_visible",
                "no master row found for the client task",
            )
        self.check(
            "13.client_cannot_upload",
            self.client.post("/files/upload/", data={"role": "publish"}),
            403,
        )
        self.check(
            "13.client_cannot_register",
            self.client.post("/files/register/", json={}),
            403,
        )
        self.check(
            "13.client_version_hides_files",
            self.client.get(f"/versions/{c['tc_version']}/"),
            200,
            test=("no 'files' key", lambda b: "files" not in b),
        )
        self.check("13.client_cannot_list_commits", self.client.get("/commits/"), 403)
        self.check(
            "13.client_cannot_create_task", self.client.post("/tasks/", json={}), 403
        )
        self.check(
            "13.client_cannot_assign",
            self.client.post(f"/tasks/{TC}/assign/", json={"add": []}),
            403,
        )

    def s14(self):
        c = self.ctx
        if not self.ens("task_pt", "commit1", "task_t", "ft_image", "ft_cache"):
            self.skip("14.lineage", "fixtures missing")
            return
        if not c.get("pub1"):
            self.skip(
                "14.lineage", "section 8 has not produced a publish file (run 8 first)"
            )
            return
        src = c["pub1"]
        name = self.n("lin")
        r = self.upload(
            self.staff,
            "export",
            "d.abc",
            rb(),
            task_id=c["task_pt"],
            export_name=name,
            file_type_name=c["ft_cache"],
            source_file_id=src,
        )
        if self.check(
            "14.source_file_id_on_upload",
            r,
            201,
            test=("source is the publish file", lambda b: b["source"] == src),
        ):
            derived = r.id
            self.check(
                "14.filter_by_source",
                self.staff.get("/files/", params={"source": src}),
                200,
                test=(
                    "derived file listed",
                    lambda b: derived in [x["id"] for x in b["results"]],
                ),
            )
        else:
            derived = None
            self.skip("14.filter_by_source", "no derived file")
        self.check(
            "14.unknown_source_404",
            self.upload(
                self.staff,
                "export",
                "d.abc",
                rb(),
                task_id=c["task_pt"],
                export_name=self.n("l2"),
                file_type_name=c["ft_cache"],
                source_file_id=str(uuid.uuid4()),
            ),
            404,
        )
        if derived:
            lf = self.staff.post(
                "/linkfiles/", json={"source": src, "target": derived, "metadata": {}}
            )
            if self.check("14.linkfile_create", lf, 201):
                self.cleanup.append(("linkfile", lf.id))
                self.check(
                    "14.linkfile_list",
                    self.staff.get("/linkfiles/", params={"source": src}),
                    200,
                    test=(
                        "link listed",
                        lambda b: lf.id in [x["id"] for x in b["results"]],
                    ),
                )
            else:
                self.skip("14.linkfile_list", "no link")
            self.check(
                "14.linkfile_self_link_400",
                self.staff.post("/linkfiles/", json={"source": src, "target": src}),
                400,
            )
            self.check("14.linkfile_client_denied", self.client.get("/linkfiles/"), 403)
            self.check(
                "14.linkfile_outsider_target_400",
                self.outsider.post(
                    "/linkfiles/", json={"source": src, "target": derived}
                ),
                400,
            )
        else:
            self.skip("14.linkfile", "no derived file")

    def s15(self):
        order = {"linkfile": 0, "checklist": 1, "comment": 2, "asset": 3, "project": 4}
        for kind, ident in sorted(self.cleanup, key=lambda x: order.get(x[0], 9)):
            if kind == "deactivate":
                self.check(
                    f"15.deactivate_user",
                    self.admin.post(f"/users/{ident}/deactivate/"),
                    204,
                )
                continue
            path = {
                "linkfile": "/linkfiles/",
                "checklist": "/checklist/",
                "comment": "/comments/",
                "asset": "/assets/",
                "project": "/projects/",
            }[kind]
            who = (
                self.admin
                if kind in ("project",)
                else (self.sup if kind in ("asset",) else self.staff)
            )
            r = who.delete(f"{path}{ident}/")
            if (
                r.status == 403
            ):  # a comment by another author: a supervisor may delete it
                r = self.sup.delete(f"{path}{ident}/")
            if (
                r.status == 404
            ):  # already removed by an earlier step, e.g. the comment deleted in section 12
                self._line("PASS", f"15.delete_{kind}", "already gone (404)")
                continue
            self.check(f"15.delete_{kind}", r, 204)

    def cleanup_command(self):
        cmd = shlex.split(self.args.cleanup_cmd) + [
            "python", "manage.py", "smoke_cleanup", "--suffix", self.sfx,
        ]
        for key in self.staging_keys:
            cmd += ["--staging-key", key]
        return cmd

    def server_cleanup(self):
        """Delete what this run left (files on disk, tasks, types, users...): the API has no routes for it."""
        cmd = self.cleanup_command()
        shown = " ".join(shlex.quote(x) for x in cmd)
        if self.args.no_cleanup:
            print(f"\nCleanup skipped (--no-cleanup). To clean this run later, from the server folder:\n  {shown}")
            return
        print("--- server cleanup")
        try:
            done = subprocess.run(
                cmd, cwd=str(Path(__file__).resolve().parents[2]),
                capture_output=True, text=True, timeout=300,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.skip("15.server_cleanup", f"could not run the cleanup command ({exc}); run it yourself:\n  {shown}")
            return
        out = (done.stdout or "").strip().splitlines()
        for line in out:
            print("      " + line)
        if done.returncode != 0:
            self.ok("15.server_cleanup", False, "command exits 0",
                    f"exit {done.returncode}: {(done.stderr or '').strip()[-300:]}\n  retry by hand: {shown}")
            return
        self.ok("15.server_cleanup", True, "command exits 0", out[-1] if out else "")
        c = self.ctx
        groups = {
            "tasks": [f"/tasks/{c[k]}/" for k in ("task_pt", "task_t", "task_tc", "task_var") if c.get(k)],
            "files": [f"/files/{c[k]}/" for k in ("wip1", "prev1", "pub1", "pub2", "tc_pub", "tc_wip", "tc_master", "bundle", "resource") if c.get(k)],
            "cut units": [f"/cutunits/{c[k]}/" for k in ("ep", "seq", "shot_pt", "shot_t", "shot_tc") if c.get(k)],
            "lookups": (
                ([f"/tasktypes/{c['tasktype']}/"] if c.get("tasktype") else [])
                + [f"/taskstatuses/{c[k]}/" for k in ("st_wip", "st_cli") if c.get(k)]
                + ([f"/prioritylevels/{c['prio']}/"] if c.get("prio") else [])
            ),
        }
        for name, paths in groups.items():
            if not paths:
                continue
            still = [x for x in paths if self.admin.get(x).status != 404]
            self.ok(f"15.removed_{name.replace(' ', '_')}", not still, f"all {len(paths)} {name} gone (404)", f"still there: {still}")
        if c.get("remote_name"):
            r = Api(self.args.base, "remote", self.args.v).login(c["remote_name"], "smoke-pw-" + self.sfx)
            self.ok("15.removed_temporary_user", r.status in (400, 401), "login as the temporary user fails", str(r.status))
        if self.args.share_root:
            root = os.path.join(self.args.share_root, SEED_PROJECT)
            left = []
            if os.path.isdir(root):
                for here, dirs, names in os.walk(root):
                    left += [os.path.join(here, x) for x in dirs + names if self.sfx in x]
            self.ok("15.removed_disk_files", not left, "nothing named with this run's suffix under the share", str(left[:3]))

    SECTIONS = {
        0: ("Auth", s0),
        1: ("Users", s1),
        2: ("Lookups", s2),
        3: ("Projects", s3),
        4: ("CutUnits", s4),
        5: ("Assets/Variations", s5),
        6: ("Tasks", s6),
        7: ("Commits/WIP", s7),
        8: ("Versions/Publish", s8),
        9: ("Exports", s9),
        10: ("Resources", s10),
        11: ("Storage", s11),
        12: ("Comments", s12),
        13: ("Access control", s13),
        14: ("Lineage/links", s14),
        15: ("Cleanup", s15),
    }

    def run(self):
        self.setup()
        todo = (
            [self.args.section]
            if self.args.section is not None
            else sorted(self.SECTIONS)
        )
        for n in todo:
            title, fn = self.SECTIONS[n]
            print(f"--- {n} {title}")
            try:
                fn(self)
            except (
                Exception
            ) as exc:  # a bug in the script must not hide the other sections
                self._line("FAIL", f"{n}.script_error", f"{type(exc).__name__}: {exc}")
        self.server_cleanup()
        counts = {
            k: sum(1 for s, _ in self.results if s == k)
            for k in ("PASS", "FAIL", "SKIP")
        }
        print(
            f"\nSummary: {counts['PASS']} passed, {counts['FAIL']} failed, {counts['SKIP']} skipped"
        )
        fails = [label for s, label in self.results if s == "FAIL"]
        if fails:
            print("Failed: " + ", ".join(fails))
        return 1 if fails else 0


def main():
    p = argparse.ArgumentParser(description="Smoke test for a live shepherd server.")
    p.add_argument(
        "--base", required=True, help="server URL, e.g. http://localhost:8000"
    )
    p.add_argument(
        "--email",
        required=True,
        help="admin email (its part before @ is tried as the username)",
    )
    p.add_argument("--password", required=True, help="admin password")
    p.add_argument(
        "--username", help="admin username, if it differs from the email's local part"
    )
    p.add_argument(
        "--smoke-password",
        default="smoke",
        help="password of the seed_smoke users (default: smoke)",
    )
    p.add_argument("--step", action="store_true", help="pause after each check")
    p.add_argument(
        "--section",
        type=int,
        choices=range(16),
        metavar="N",
        help="run one section (0-15)",
    )
    p.add_argument("-v", action="store_true", help="print request bodies")
    p.add_argument(
        "--cleanup-cmd", default="docker compose exec -T shepherd",
        help="how to run a command on the server, started in the server's repo folder (default: %(default)s)",
    )
    p.add_argument("--no-cleanup", action="store_true", help="keep everything this run created (for inspection)")
    p.add_argument(
        "--share-root",
        help="path where this machine sees SERVER_STORAGE_ROOT; enables direct register checks",
    )
    args = p.parse_args()
    args.verbose_setup = False
    sys.exit(Smoke(args).run())


if __name__ == "__main__":
    main()
