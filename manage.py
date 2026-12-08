#!/usr/bin/env python
"""Utilidad de línea de comandos de Django para SensIce."""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv


def main() -> None:
    """Carga variables de entorno y ejecuta tareas administrativas de Django."""
    base_dir = Path(__file__).resolve().parent
    load_dotenv(base_dir / ".env")

    env_name = os.getenv("DJANGO_ENV", "development").strip().lower()
    default_module = (
        "config.settings.production"
        if env_name == "production"
        else "config.settings.development"
    )
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", default_module)

    from django.core.management import execute_from_command_line

    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
