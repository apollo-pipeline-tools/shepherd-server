from django.core.management.base import BaseCommand, CommandError

from files.services import PruneStagingResult, prune_staging


class Command(BaseCommand):
    help = (
        "Delete leftovers of transfers that never finished: old blobs in FILE_STAGING_ROOT "
        "(except files still waiting for their copy), old files in SERVER_STORAGE_ROOT/_staging, "
        "and old *.<hex>.tmp files under the project folders. Nothing else is touched."
    )

    def add_arguments(self, parser):
        parser.add_argument("--hours", type=float, default=24, help="only things older than this (default 24)")
        parser.add_argument("--dry-run", action="store_true", help="list what would be deleted; change nothing")

    def handle(self, *args, hours=24, dry_run=False, **options):
        if hours < 0:
            raise CommandError("--hours must be 0 or more.")
        result = prune_staging(hours, dry_run=dry_run)
        verb = "would delete" if dry_run else "deleted"
        for label, items in (
            ("staging blob", result.blobs),
            ("_staging file", result.staged),
            ("temp file", result.tmps),
        ):
            for path, size in items:
                self.stdout.write(f"{verb}: {label} {path} ({size} bytes)")
            self.stdout.write(
                f"{verb.capitalize()} {len(items)} {label}(s), {PruneStagingResult.total(items)} bytes."
            )
        for path, reason in result.errors:
            self.stderr.write(f"could not remove {path}: {reason}")
        if result.errors:
            raise CommandError(f"{len(result.errors)} file(s) could not be removed.")
