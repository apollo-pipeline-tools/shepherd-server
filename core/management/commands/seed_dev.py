from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from files.models import FileType
from productions.models import CutUnit, Project
from tasks.models import PriorityLevel, Task, TaskStatus, TaskType
from users.models import Department, Role, User

EMAIL = "artist@dev.local"
PASSWORD = "dev"


class Command(BaseCommand):
    help = (
        "Dev only: create a sample admin user, project, cut units, task type, status, "
        "file types and task. Safe to run again; existing rows are left as they are."
    )

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_dev only runs with DEBUG on; it makes a user with a known password.")

        with transaction.atomic():
            self.created = 0
            role = self.get(Role, "role", name="Dev Admin", defaults={"is_admin": True})
            if not role.is_admin:  # a pre-existing role of that name must really be admin
                role.is_admin = True
                role.save()

            user = User.objects.filter(email=EMAIL).first()
            if user is None:
                user = User.objects.create_user(
                    username="artist", email=EMAIL, password=PASSWORD, role=role
                )
                self.note("user", user, True)
            else:
                self.note("user", user, False)

            project = self.get(
                Project, "project", code="prj",
                defaults={
                    "name": "Dev Project", "production_type": "film",
                    "status": "active", "root_dir": "prj",
                },
            )
            project.team.add(user)

            episode = self.get(
                CutUnit, "episode", project=project, name="ep01", type="episode"
            )
            sequence = self.get(
                CutUnit, "sequence", project=project, name="sq010", type="sequence",
                defaults={"parent": episode},
            )
            shot = self.get(
                CutUnit, "shot", project=project, name="sh0100", type="shot",
                defaults={"parent": sequence, "start_frame": 1001, "end_frame": 1080},
            )

            department = self.get(
                Department, "department", short_name="anm",
                defaults={"name": "Animation", "color": "#3366cc"},
            )
            task_type = self.get(
                TaskType, "task type", short_name="anm",
                defaults={
                    "name": "Animation", "color": "#3366cc", "department": department,
                    "dcc_tool": "maya", "type": "production", "rank": 1,
                },
            )
            status = self.get(
                TaskStatus, "task status", short_name="wip",
                defaults={"name": "In Progress", "color": "#e0a030", "priority": 1},
            )
            priority = self.get(
                PriorityLevel, "priority", name="Normal",
                defaults={"rank": 1, "color": "#888888"},
            )
            project.task_types.add(task_type)
            project.task_statuses.add(status)

            for name, extensions in (
                ("maya_scene", ["ma"]),
                ("alembic", ["abc"]),
                ("texture_set", ["exr", "tx", "png"]),
            ):
                self.get(
                    FileType, f"file type {name}", name=name,
                    defaults={"extensions": extensions, "package": False},
                )

            self.get(
                Task, "task anm", cut_unit=shot, type=task_type,
                defaults={"status": status, "priority": priority},
            )

        self.stdout.write(
            f"Done: {self.created} created. Log in as {EMAIL} / {PASSWORD}."
        )

    def get(self, model, label, defaults=None, **lookup):
        obj, created = model.objects.get_or_create(defaults=defaults or {}, **lookup)
        self.note(label, obj, created)
        return obj

    def note(self, label, obj, created):
        self.created += created
        self.stdout.write(f"{'created' if created else 'exists '} {label}: {obj.id}")
