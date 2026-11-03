from django.apps import AppConfig


class NamingConfig(AppConfig):
    name = "naming"

    def ready(self):
        from . import checks  # noqa: F401  (registers the system check)
