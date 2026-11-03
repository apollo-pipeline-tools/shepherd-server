# Run with: python manage.py check_naming_rules
from django.core.management.base import BaseCommand, CommandError

from naming import NamingError, get_naming_rules
from naming.preview import preview


class Command(BaseCommand):
    help = "Validate the naming rules file and print sample paths for every entity kind and role."

    def add_arguments(self, parser):
        parser.add_argument(
            "--path", help="Rules file (default: settings.NAMING_RULES_PATH)"
        )

    def handle(self, *args, **opts):
        try:
            rules = get_naming_rules(opts.get("path"))
        except NamingError as exc:
            raise CommandError(str(exc))
        self.stdout.write(self.style.SUCCESS("Rules are valid. Sample output:\n"))
        for line in preview(rules):
            self.stdout.write(line)
