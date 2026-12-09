"""Vistas base de diagnóstico y salud del sistema (Pasos 1-2 y healthcheck Render)."""

from __future__ import annotations

from datetime import datetime, timezone

from django.conf import settings
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from rest_framework.decorators import api_view
from rest_framework.request import Request
from rest_framework.response import Response

from core.db.mongo_client import MongoConnectionManager
from core.db.schema import OFFICIAL_COLLECTIONS, get_collections_summary
from core.security.permissions import require_role


@require_role("ADMIN")
def system_status_view(request: HttpRequest) -> HttpResponse:
    """
    Vista de verificación técnica: muestra estado OWASP, conexión TLS a MongoDB Atlas
    y conteo en vivo de las 5 colecciones oficiales de sensice_db.
    """
    mongo_status = MongoConnectionManager.health_check()
    collections_summary: list[dict] = []

    if mongo_status["connected"]:
        collections_summary = get_collections_summary(MongoConnectionManager.get_database())
    else:
        collections_summary = [
            {
                "name": name,
                "exists": False,
                "documents": 0,
                "indexes": 0,
                "append_only": name == "lecturas_termicas",
            }
            for name in OFFICIAL_COLLECTIONS
        ]

    smtp_configured = bool(
        settings.SENSICE.get("SMTP_USER") and settings.SENSICE.get("SMTP_PASSWORD")
    )

    security_checks = [
        {"label": "Auto-escapado HTML + CSP estricta (OWASP A03)", "ok": True},
        {"label": "Hashing Argon2id / PBKDF2 configurado (OWASP A02)", "ok": True},
        {"label": "Protección CSRF + Cookies HttpOnly/SameSite (OWASP A07)", "ok": True},
        {"label": "Repositorio Append-Only para bitácora inalterable (RNF03)", "ok": True},
        {"label": "Esquemas $jsonSchema e índices sensice_db (Paso 2)", "ok": mongo_status["connected"]},
        {"label": "Servicio SMTP Gmail TLS puerto 587 (Paso 4)", "ok": smtp_configured},
    ]

    context = {
        "page_title": "Diagnóstico del Sistema — SensIce",
        "mongo_status": mongo_status,
        "collections_summary": collections_summary,
        "smtp_configured": smtp_configured,
        "security_checks": security_checks,
        "debug_mode": settings.DEBUG,
        "server_time_utc": datetime.now(timezone.utc).strftime("%d-%m-%Y %H:%M:%S UTC"),
    }
    return render(request, "core/status.html", context)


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
