from django.core import checks

from .errors import NamingError
from .provider import get_naming_rules


@checks.register()
def check_naming_rules(app_configs, **kwargs):
    try:
        get_naming_rules()
    except NamingError as exc:
        return [
            checks.Error(
                str(exc),
                hint="Fix the file at settings.NAMING_RULES_PATH; "
                "run `manage.py check_naming_rules` for details.",
                id="naming.E001",
            )
        ]
    return []
