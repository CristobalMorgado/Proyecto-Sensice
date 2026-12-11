"""Configuración de la app core de Django."""

import os

from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "Núcleo SensIce"

    def ready(self) -> None:
        # En runserver con autoreload, iniciar el watchdog únicamente en el proceso hijo activo
        if os.environ.get("RUN_MAIN") == "true" or os.environ.get("DJANGO_ENV") == "production":
            from apps.monitoring.services import start_connectivity_watchdog_daemon

            start_connectivity_watchdog_daemon()
