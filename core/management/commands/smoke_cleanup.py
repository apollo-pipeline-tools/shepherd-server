import os
import re
import shutil
import uuid

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import IdempotencyKey
from files.models import File, FileType
from files.storage import ProductionPathError, get_production_path, get_staging_path
from productions.models import Asset, CutUnit, Project
from tasks.models import PriorityLevel, Task, TaskStatus, TaskType
from users.models import JWTToken, User

SEED_PROJECT = "smoke-seed"
HEX6 = r"[0-9a-f]{6}"
# where tools/smoke/smoke.py leaves its suffix in the names it creates
DISCOVER = (
    (TaskType, "short_name", re.compile(rf"^st({HEX6})$")),
    (TaskStatus, "short_name", re.compile(rf"^st_(?:wip|cli)({HEX6})$")),
    (PriorityLevel, "name", re.compile(rf"^Smoke ({HEX6})$")),
    (FileType, "name", re.compile(rf"^smk_[a-z]+_({HEX6})$")),
    (Project, "code", re.compile(rf"^smk({HEX6})$")),
    (User, "username", re.compile(rf"^smk_remote_({HEX6})$")),
)


class Command(BaseCommand):
    help = (
        "Dev only: remove everything one tools/smoke/smoke.py run created (--suffix HEX6), or the "
        "leftovers of every run (--all): its files on disk, then its database rows. The seed users, "
        "roles, department and the smoke-seed project itself are kept."
    )

    def add_arguments(self, parser):
        parser.add_argument("--suffix", help="the run's 6-hex suffix (printed at the top of the smoke output)")
        parser.add_argument("--all", action="store_true", help="every suffix found, and empty the smoke-seed folder on disk")
        parser.add_argument("--staging-key", action="append", default=[], help="a blob the run parked via /files/staging/ (repeatable)")
        parser.add_argument("--dry-run", action="store_true", help="report what would go, change nothing")

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("smoke_cleanup only runs with DEBUG on; it deletes data.")
        if bool(options["suffix"]) == bool(options["all"]):
            raise CommandError("Give exactly one of --suffix or --all.")
        self.dry = options["dry_run"]
        self.removed_files = 0
        self.removed_bytes = 0
        if options["suffix"]:
            if not re.fullmatch(HEX6, options["suffix"]):
                raise CommandError("--suffix must be 6 lowercase hex characters.")
            suffixes = [options["suffix"]]
        else:
            suffixes = self.discover()
        for sfx in suffixes:
            self.clean(sfx)
        for key in options["staging_key"]:
            self.remove_blob(key)
        if options["all"]:
            self.wipe_seed_folder()
            self.delete("login sessions", JWTToken.objects.filter(browser__startswith="shepherd-smoke/"))
        verb = "would remove" if self.dry else "removed"
        self.stdout.write(f"Done: {verb} {self.removed_files} file(s) ({self.removed_bytes} bytes) on disk; "
                          f"suffixes: {', '.join(suffixes) or 'none'}.")

    # ------------------------------------------------------------------ helpers
    def discover(self):
        found = set()
        for model, field, pattern in DISCOVER:
            for value in model.objects.values_list(field, flat=True):
                m = pattern.match(value or "")
                if m:
                    found.add(m.group(1))
        return sorted(found)

    def say(self, label, n):
        self.stdout.write(f"  {label}: {n}")

    def delete(self, label, qs):
        n = qs.count()
        if n:
            if not self.dry:
                qs.delete()
            self.say(label, n)

    def remove_path(self, path):
        try:
            size = os.path.getsize(path)
            if not os.path.isfile(path) or os.path.islink(path):
                return
            if not self.dry:
                os.remove(path)
        except OSError:
            return
        self.removed_files += 1
        self.removed_bytes += size

    def remove_blob(self, key):
        try:
            key = str(uuid.UUID(str(key)))
        except ValueError:
            self.stderr.write(f"not a staging key, ignored: {key}")
            return
        self.remove_path(get_staging_path(key))

    def remove_file_from_disk(self, f):
        self.remove_blob(f.storage_key)
        try:
            path = get_production_path(f)
        except ProductionPathError:
            return
        if f.kind == "bundle":  # path is the export folder; only the members the manifest lists go
            for member in f.manifest or []:
                self.remove_path(os.path.join(path, member["name"]))
        else:
            self.remove_path(path)

    def prune_empty_dirs(self, project, sfx):
        """Remove empty folders under the project root whose path carries the suffix."""
        root = os.path.join(settings.SERVER_STORAGE_ROOT, project.root_dir)
        if self.dry or not os.path.isdir(root):
            return
        for here, dirs, _ in os.walk(root, topdown=False):
            if sfx in os.path.relpath(here, root):
                try:
                    os.rmdir(here)  # fails (and is skipped) unless empty
                except OSError:
                    pass

    # ------------------------------------------------------------------ one run
    def clean(self, sfx):
        self.stdout.write(f"suffix {sfx}:")
        tasks = Task.objects.filter(type__short_name=f"st{sfx}")
        files = File.objects.filter(task__in=tasks).select_related("project")
        projects = list(Project.objects.filter(code=SEED_PROJECT))
        for f in files:
            self.remove_file_from_disk(f)
        with transaction.atomic():
            self.delete("files", files)  # links, annotations and version/commit links go with them
            self.delete("tasks (with versions, commits, comments, checklists)", tasks)
            seed = Project.objects.filter(code=SEED_PROJECT)
            self.delete("cut units", CutUnit.objects.filter(project__in=seed, name__regex=rf"^(ep|sq|sh|sx|sy){sfx}$"))
            self.delete("assets (with variations)", Asset.objects.filter(project__in=seed, name=f"bush{sfx}"))
            self.delete("throwaway project", Project.objects.filter(code=f"smk{sfx}"))
            self.delete("task types", TaskType.objects.filter(short_name=f"st{sfx}"))
            self.delete("task statuses", TaskStatus.objects.filter(short_name__in=[f"st_wip{sfx}", f"st_cli{sfx}"]))
            self.delete("priority levels", PriorityLevel.objects.filter(name=f"Smoke {sfx}"))
            self.delete("file types", FileType.objects.filter(name__regex=rf"^smk_[a-z]+_{sfx}$"))
            self.delete("idempotency keys", IdempotencyKey.objects.filter(key=f"smoke-{sfx}"))
            self.delete("login sessions", JWTToken.objects.filter(browser__startswith=f"shepherd-smoke/{sfx}"))
            self.delete("temporary user", User.objects.filter(username=f"smk_remote_{sfx}"))
        for project in projects:
            self.prune_empty_dirs(project, sfx)

    def wipe_seed_folder(self):
        """--all: the smoke-seed project exists only for smoke runs, so empty its folder on disk."""
        project = Project.objects.filter(code=SEED_PROJECT).first()
        if project is None or project.root_dir != SEED_PROJECT:
            return
        root = os.path.join(settings.SERVER_STORAGE_ROOT, project.root_dir)
        if not os.path.isdir(root) or os.path.realpath(root) == os.path.realpath(settings.SERVER_STORAGE_ROOT):
            return
        for entry in os.listdir(root):
            path = os.path.join(root, entry)
            if os.path.isdir(path) and not os.path.islink(path):
                for here, _, names in os.walk(path):
                    for name in names:
                        self.remove_path(os.path.join(here, name))
                if not self.dry:
                    shutil.rmtree(path, ignore_errors=True)
            else:
                self.remove_path(path)
