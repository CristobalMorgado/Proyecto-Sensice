"""Endpoint JSON de salud del servicio para monitoreo de disponibilidad (Render / RNF10)."""

from __future__ import annotations

from datetime import datetime, timezone

from django.conf import settings
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response

from core.db.mongo_client import MongoConnectionManager


@api_view(["GET"])
def health_api_view(request: Request) -> Response:
    """Endpoint JSON de salud para monitoreo y chequeo de disponibilidad (99,5% RNF10)."""
    mongo_status = MongoConnectionManager.health_check()
    return Response(
        {
            "service": "SensIce API",
            "clinic": settings.SENSICE["CLINIC_NAME"],
            "status": "ok",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "database": {
                "configured": mongo_status["configured"],
                "connected": mongo_status["connected"],
                "name": mongo_status["database"],
                "latency_ms": mongo_status["latency_ms"],
                "collections_count": len(mongo_status["collections"]),
            },
        }
    )
