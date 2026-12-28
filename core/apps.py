from django.apps import AppConfig


class CoreConfig(AppConfig):
    name = "core"

    def ready(self) -> None:
        from django.core.checks import Tags, register

        from core.checks import check_production_origins

        register(Tags.security, deploy=True)(check_production_origins)
