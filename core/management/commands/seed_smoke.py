from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from productions.models import Asset, AssetType, Project
from users.models import Department, Role, User

# username -> role name
USERS = {
    "smoke_supervisor": "supervisor",
    "smoke_staff": "staff",
    "smoke_outsider": "staff",
    "smoke_client": "client",
}
ROLES = {
    "admin": {"is_admin": True},
    "supervisor": {"is_supervisor": True},
    "staff": {},
    "client": {"is_client": True},
}


class Command(BaseCommand):
    help = (
        "Dev only: the roles and users tools/smoke/smoke.py logs in as "
        "(smoke_supervisor, smoke_staff, smoke_outsider, smoke_client), a 'smoke' department "
        "and the 'smoke-seed' project (client attached, one asset, one asset type). Safe to run again; existing rows are kept, passwords are only set on new users."
    )

    def add_arguments(self, parser):
        parser.add_argument("--password", default="smoke", help="password for NEW smoke users")

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError("seed_smoke only runs with DEBUG on; it makes users with a known password.")
        with transaction.atomic():
            roles = {}
            for name, flags in ROLES.items():
                role, created = Role.objects.get_or_create(name=name, defaults=flags)
                for flag, value in flags.items():  # an existing role of that name must carry the flags
                    if not getattr(role, flag):
                        setattr(role, flag, value)
                        role.save()
                roles[name] = role
                self.stdout.write(f"{'created' if created else 'exists '} role {name}")
            dept, created = Department.objects.get_or_create(
                short_name="smoke", defaults={"name": "Smoke", "color": "#999999"}
            )
            self.stdout.write(f"{'created' if created else 'exists '} department smoke")
            for username, role_name in USERS.items():
                user = User.objects.filter(username=username).first()
                created = user is None
                if created:
                    user = User.objects.create_user(
                        username=username, email=f"{username}@smoke.local",
                        password=options["password"], role=roles[role_name],
                    )
                elif user.role_id != roles[role_name].id:
                    user.role = roles[role_name]
                    user.save(update_fields=["role"])
                if username == "smoke_staff":  # the smoke script reads the department id from here
                    user.departments.add(dept)
                self.stdout.write(f"{'created' if created else 'exists '} user {username} ({role_name})")

            # The API has no routes for asset types or for attaching clients, so the smoke
            # script finds the asset type through the seed asset below and works inside
            # this project, which smoke_client is already attached to.
            asset_type, _ = AssetType.objects.get_or_create(
                short_name="smk", defaults={"name": "Smoke"}
            )
            project, created = Project.objects.get_or_create(
                code="smoke-seed",
                defaults={"name": "Smoke Seed", "production_type": "film", "status": "active"},
            )
            project.clients.add(User.objects.get(username="smoke_client"))
            Asset.objects.filter(project=project, name="smokeseed").first() or Asset.objects.create(
                project=project, name="smokeseed", type=asset_type
            )
            self.stdout.write(f"{'created' if created else 'exists '} project smoke-seed (client attached, seed asset)")
