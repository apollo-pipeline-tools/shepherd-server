from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from files.services import prune_wip_files
from productions.models import Project


class Command(BaseCommand):
    help = (
        "Remove old WIP files and previews (disk and soft-delete), keeping the files of each task's "
        "latest N commits and of every commit linked to a version. Commits are never deleted."
    )

    def add_arguments(self, parser):
        parser.add_argument("--keep", type=int, help="commits to keep per task (default: WIP_KEEP_LAST)")
        parser.add_argument("--dry-run", action="store_true", help="list what would be removed; change nothing")
        parser.add_argument("--project", metavar="CODE", help="only this project")

    def handle(self, *args, keep=None, dry_run=False, project=None, **options):
        if keep is None:
            keep = settings.WIP_KEEP_LAST
        if keep is None:
            self.stdout.write("WIP pruning disabled (pass --keep N or set WIP_KEEP_LAST).")
            return
        if keep < 0:
            raise CommandError("--keep must be 0 or more.")

        project_obj = None
        if project:
            project_obj = Project.objects.filter(code=project.strip().lower()).first()
            if project_obj is None:
                raise CommandError(f"No project with code {project!r}.")

        result = prune_wip_files(keep, project=project_obj, dry_run=dry_run)
        for f in result.files:
            self.stdout.write(f"{'would delete' if dry_run else 'deleted'}: {f.path} ({f.size or 0} bytes)")
        for f, reason in result.errors:
            self.stderr.write(f"could not remove {f.path}: {reason}")
        verb = "Would delete" if dry_run else "Deleted"
        self.stdout.write(f"{verb} {len(result.files)} wip/preview file(s), {result.bytes} bytes (keeping the last {keep} commits per task, plus any linked to a version).")
        if result.errors:
            raise CommandError(f"{len(result.errors)} file(s) could not be removed.")
