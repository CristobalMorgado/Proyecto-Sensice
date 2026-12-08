"""Punto de entrada WSGI para servidores de producción (Gunicorn / Render)."""

import os
from pathlib import Path

from django.core.wsgi import get_wsgi_application
from dotenv import load_dotenv

base_dir = Path(__file__).resolve().parent.parent
load_dotenv(base_dir / ".env")

env_name = os.getenv("DJANGO_ENV", "production").strip().lower()
default_module = (
    "config.settings.production"
    if env_name == "production"
    else "config.settings.development"
)
os.environ.setdefault("DJANGO_SETTINGS_MODULE", default_module)

application = get_wsgi_application()
