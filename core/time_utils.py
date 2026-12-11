"""
Utilidades centralizadas de fecha y zona horaria oficial de Chile (America/Santiago).
Evita duplicación de conversiones UTC -> Chile entre monitoreo, inventario y reportes.
"""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

CHILE_TZ = ZoneInfo("America/Santiago")


def to_utc_iso(dt: datetime | None) -> str | None:
    """Serializa un datetime a ISO-8601 UTC explícito (+00:00), corrigiendo datetimes naive."""
    if not isinstance(dt, datetime):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def to_chile_datetime(dt: datetime | None) -> datetime | None:
    """Convierte un datetime (UTC o naive) a la zona horaria oficial de Chile."""
    if not isinstance(dt, datetime):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(CHILE_TZ)


def format_chile_parts(dt: datetime | None) -> tuple[str, str, str]:
    """Retorna (fecha_dd_mm_yyyy, hora_hh_mm_ss, fecha_hora_completa) en horario de Chile."""
    chile_dt = to_chile_datetime(dt)
    if chile_dt is None:
        return "--", "--", "--"
    fecha = chile_dt.strftime("%d-%m-%Y")
    hora = chile_dt.strftime("%H:%M:%S")
    return fecha, hora, f"{fecha} {hora}"


def format_chile_timestamp(dt: datetime) -> str:
    """Formatea un datetime UTC a hora oficial de Chile para notificaciones y trazabilidad."""
    _, _, full = format_chile_parts(dt)
    return f"{full} (Chile)" if full != "--" else "--"
