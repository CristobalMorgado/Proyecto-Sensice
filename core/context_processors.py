"""Context processors globales compartidos por todas las plantillas HTML."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.http import HttpRequest


def sensice_globals(request: HttpRequest) -> dict[str, Any]:
    """Expone datos seguros de marca y sesión a las plantillas heredadas."""
    return {
        "SENSICE_CLINIC_NAME": settings.SENSICE["CLINIC_NAME"],
        "SENSICE_EQUIPMENT_CODE": settings.SENSICE["DEFAULT_EQUIPMENT_CODE"],
        "SENSICE_EQUIPMENT_NAME": settings.SENSICE["DEFAULT_EQUIPMENT_NAME"],
        "SENSICE_EQUIPMENT_LOCATION": settings.SENSICE["DEFAULT_EQUIPMENT_LOCATION"],
        "SENSICE_APP_VERSION": "1.0.0",
        "SENSICE_CURRENT_USER": getattr(request, "sensice_user", None),
    }
