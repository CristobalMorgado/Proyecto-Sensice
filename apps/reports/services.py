"""
Servicios de Bitácora Histórica Inalterable y Exportación CSV/PDF (HU07 / RF09 / RNF03 / CU04).
- Consulta indexada de solo lectura sobre lecturas_termicas e incidentes_alertas.
- Filtros por rango de fechas, rango de horas (Chile) y tipo de evento (ALL / ALERTS / NORMAL).
- Exportación CSV con columnas separadas Fecha y Hora (saneadas contra CSV Injection — OWASP A03).
- Exportación PDF técnica limpia con ReportLab respetando exactamente el filtro elegido.
"""

from __future__ import annotations

import csv
import io
import logging
from datetime import date, datetime, time as dt_time, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from django.conf import settings
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.platypus import Image as RLImage
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from apps.monitoring.repositories import (
    EquipoRepository,
    IncidenteRepository,
    LecturaRepository,
)
from core.exceptions import DomainValidationError, ResourceNotFoundError
from core.security.validators import sanitize_csv_cell

security_logger = logging.getLogger("sensice.security")

CHILE_TZ = ZoneInfo("America/Santiago")

EVENT_FILTER_LABELS = {
    "ALL": "Todos los registros",
    "ALERTS": "Solo alertas y preventivos",
    "NORMAL": "Solo lecturas normales",
}


def _parse_hhmm(value: str | None, field_label: str) -> dt_time | None:
    if not value or not value.strip():
        return None
    raw = value.strip()
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).time()
        except ValueError:
            continue
    raise DomainValidationError(f"{field_label} inválida. Usa el formato HH:MM.")


def parse_chile_date_and_time_filters(
    desde_str: str | None,
    hasta_str: str | None,
    hora_desde_str: str | None = None,
    hora_hasta_str: str | None = None,
) -> dict[str, Any]:
    """
    Valida y normaliza filtros de fecha (YYYY-MM-DD) y/o hora (HH:MM) en zona America/Santiago.
    - Permite filtrar por fechas, por horas únicamente, o por combinación exacta fecha + hora.
    """
    desde_date: date | None = None
    hasta_date: date | None = None

    if desde_str and desde_str.strip():
        try:
            desde_date = date.fromisoformat(desde_str.strip())
        except ValueError as exc:
            raise DomainValidationError("Fecha 'Desde' inválida. Usa el formato AAAA-MM-DD.") from exc

    if hasta_str and hasta_str.strip():
        try:
            hasta_date = date.fromisoformat(hasta_str.strip())
        except ValueError as exc:
            raise DomainValidationError("Fecha 'Hasta' inválida. Usa el formato AAAA-MM-DD.") from exc

    if desde_date and hasta_date and desde_date > hasta_date:
        raise DomainValidationError(
            "La fecha de inicio ('Desde') no puede ser posterior a la fecha de término ('Hasta')."
        )

    hora_desde = _parse_hhmm(hora_desde_str, "Hora 'Desde'")
    hora_hasta = _parse_hhmm(hora_hasta_str, "Hora 'Hasta'")

    # Si no hay fechas o es el mismo día, validar hora_desde <= hora_hasta
    same_or_no_dates = (desde_date is None and hasta_date is None) or (
        desde_date is not None and hasta_date is not None and desde_date == hasta_date
    )
    if same_or_no_dates and hora_desde and hora_hasta and hora_desde > hora_hasta:
        raise DomainValidationError(
            "La hora de inicio ('Hora Desde') no puede ser posterior a 'Hora Hasta'."
        )

    # Si hay fechas definidas, combinar fecha + hora exacta para el rango UTC de MongoDB
    start_utc: datetime | None = None
    end_utc: datetime | None = None
    time_of_day_only = False

    if desde_date or hasta_date:
        start_time = hora_desde if (desde_date and hora_desde) else dt_time.min
        end_time = (
            hora_hasta.replace(second=59, microsecond=999999)
            if (hasta_date and hora_hasta)
            else dt_time.max
        )
        if desde_date:
            start_utc = datetime.combine(desde_date, start_time, tzinfo=CHILE_TZ).astimezone(
                timezone.utc
            )
        if hasta_date:
            end_utc = datetime.combine(hasta_date, end_time, tzinfo=CHILE_TZ).astimezone(
                timezone.utc
            )
        # Si puso solo una fecha (ej. solo Desde o solo Hasta) y ambas horas, filtrar también por franja diaria
        if (hora_desde or hora_hasta) and not (desde_date and hasta_date):
            time_of_day_only = True
    elif hora_desde or hora_hasta:
        # Filtro exclusivamente por franja horaria del día
        time_of_day_only = True

    return {
        "start_utc": start_utc,
        "end_utc": end_utc,
        "desde_date": desde_date,
        "hasta_date": hasta_date,
        "hora_desde": hora_desde,
        "hora_hasta": hora_hasta,
        "time_of_day_only": time_of_day_only,
    }


def _to_chile_dt(dt: datetime | None) -> datetime | None:
    if not isinstance(dt, datetime):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(CHILE_TZ)


def _matches_time_of_day(
    dt: datetime | None,
    hora_desde: dt_time | None,
    hora_hasta: dt_time | None,
) -> bool:
    chile_dt = _to_chile_dt(dt)
    if chile_dt is None:
        return False
    local_t = chile_dt.time()
    if hora_desde and local_t < hora_desde:
        return False
    if hora_hasta and local_t > hora_hasta.replace(second=59, microsecond=999999):
        return False
    return True


def _format_chile_parts(dt: datetime | None) -> tuple[str, str, str]:
    """Retorna (fecha_dd_mm_yyyy, hora_hh_mm_ss, fecha_hora_completa)."""
    chile_dt = _to_chile_dt(dt)
    if chile_dt is None:
        return "--", "--", "--"
    fecha = chile_dt.strftime("%d-%m-%Y")
    hora = chile_dt.strftime("%H:%M:%S")
    return fecha, hora, f"{fecha} {hora}"


def _is_alert_or_preventive(lectura: dict[str, Any]) -> bool:
    return lectura.get("evento") in {"PREVENTIVO", "CRITICO"} or lectura.get("estado_energia") == "CORTE_220V"


def _describe_event(lectura: dict[str, Any], incidente: dict[str, Any] | None) -> str:
    estado_energia = lectura.get("estado_energia", "NORMAL")
    evento = lectura.get("evento", "NORMAL")

    if estado_energia == "CORTE_220V":
        smtp_txt = "Correo Enviado" if (incidente and incidente.get("notificado_smtp")) else "Alerta Registrada"
        base = f"CORTE DE LUZ 220V (Batería Respaldo — {smtp_txt})"
    elif evento == "CRITICO":
        smtp_txt = "Correo Enviado" if (incidente and incidente.get("notificado_smtp")) else "Alerta Registrada"
        base = f"ALERTA TÉRMICA 2da Lectura ({smtp_txt})"
    elif evento == "PREVENTIVO":
        return "1ra Lectura fuera de rango (Preventivo — Confirmando)"
    else:
        return "Lectura Normal"

    if incidente:
        if incidente.get("estado") == "ATENDIDO":
            quien = incidente.get("atendido_por_nombre") or "Personal"
            return f"{base} · Atendido por {quien}"
        return f"{base} · Pendiente de atención"
    return base


class AuditReportService:
    """Servicio de solo lectura para bitácora histórica y generación de reportes CSV/PDF."""

    ALLOWED_EVENT_FILTERS = {"ALL", "ALERTS", "NORMAL"}

    def __init__(
        self,
        *,
        equipo_repo: EquipoRepository | None = None,
        lectura_repo: LecturaRepository | None = None,
        incidente_repo: IncidenteRepository | None = None,
    ) -> None:
        self.equipo_repo = equipo_repo or EquipoRepository()
        self.lectura_repo = lectura_repo or LecturaRepository()
        self.incidente_repo = incidente_repo or IncidenteRepository()

    def query_audit_log(
        self,
        *,
        desde: str | None = None,
        hasta: str | None = None,
        hora_desde: str | None = None,
        hora_hasta: str | None = None,
        event_filter: str = "ALL",
        limit: int = 1000,
        codigo_equipo: str | None = None,
    ) -> dict[str, Any]:
        parsed = parse_chile_date_and_time_filters(desde, hasta, hora_desde, hora_hasta)
        filter_mode = (event_filter or "ALL").strip().upper()
        if filter_mode not in self.ALLOWED_EVENT_FILTERS:
            filter_mode = "ALL"

        code = codigo_equipo or settings.SENSICE["DEFAULT_EQUIPMENT_CODE"]
        equipo = self.equipo_repo.find_by_code(code)
        if not equipo:
            raise ResourceNotFoundError(
                f"El equipo '{code}' no está inicializado. Ejecuta seed_sensice."
            )

        equipo_id = equipo["_id"]
        lecturas = self.lectura_repo.find_by_date_range(
            equipo_id,
            start_utc=parsed["start_utc"],
            end_utc=parsed["end_utc"],
            limit=limit,
        )
        incidentes_raw = self.incidente_repo.find_by_date_range(
            equipo_id,
            start_utc=parsed["start_utc"],
            end_utc=parsed["end_utc"],
            limit=500,
        )

        # Aplicar filtro horario diario cuando el usuario filtró por horas
        if parsed["time_of_day_only"]:
            lecturas = [
                lec
                for lec in lecturas
                if _matches_time_of_day(
                    lec.get("timestamp"), parsed["hora_desde"], parsed["hora_hasta"]
                )
            ]
            incidentes_raw = [
                inc
                for inc in incidentes_raw
                if _matches_time_of_day(
                    inc.get("timestamp"), parsed["hora_desde"], parsed["hora_hasta"]
                )
            ]

        incident_by_reading = {
            str(inc["lectura_id"]): inc for inc in incidentes_raw if inc.get("lectura_id")
        }

        registros: list[dict[str, Any]] = []
        included_reading_ids: set[str] = set()

        for lec in lecturas:
            is_alert = _is_alert_or_preventive(lec)
            if filter_mode == "ALERTS" and not is_alert:
                continue
            if filter_mode == "NORMAL" and is_alert:
                continue

            lec_id_str = str(lec["_id"])
            included_reading_ids.add(lec_id_str)
            inc = incident_by_reading.get(lec_id_str)
            ts = lec.get("timestamp")
            fecha_cl, hora_cl, fecha_hora_cl = _format_chile_parts(ts)

            registros.append(
                {
                    "id": lec_id_str,
                    "timestamp": ts.isoformat() if isinstance(ts, datetime) else "",
                    "fecha_cl": fecha_cl,
                    "hora_cl": hora_cl,
                    "fecha_hora_cl": fecha_hora_cl,
                    "codigo_equipo": equipo["codigo_equipo"],
                    "temperatura": round(float(lec.get("temperatura", 0.0)), 2),
                    "estado_energia": lec.get("estado_energia", "NORMAL"),
                    "suministro_label": (
                        "Batería Respaldo (Corte 220V)"
                        if lec.get("estado_energia") == "CORTE_220V"
                        else "Red Eléctrica (220V)"
                    ),
                    "evento": lec.get("evento", "NORMAL"),
                    "descripcion_evento": _describe_event(lec, inc),
                    "incidente_estado": inc.get("estado") if inc else None,
                    "notificado_smtp": bool(inc.get("notificado_smtp")) if inc else False,
                }
            )

        # Filtrar incidentes estrictamente coherentes con el tipo de evento elegido:
        # Si el usuario pidió "Solo lecturas normales", NO deben aparecer incidentes críticos.
        if filter_mode == "NORMAL":
            incidentes_filtrados: list[dict[str, Any]] = []
        else:
            incidentes_filtrados = [
                inc
                for inc in incidentes_raw
                if str(inc.get("lectura_id", "")) in included_reading_ids
            ]

        incidentes_serializados = []
        for inc in incidentes_filtrados:
            _, _, ts_cl = _format_chile_parts(inc.get("timestamp"))
            _, _, att_cl = _format_chile_parts(inc.get("fecha_atencion"))
            incidentes_serializados.append(
                {
                    "id": str(inc["_id"]),
                    "fecha_hora_cl": ts_cl,
                    "tipo_alerta": inc.get("tipo_alerta", ""),
                    "temperatura_registrada": round(float(inc.get("temperatura_registrada", 0.0)), 2),
                    "notificado_smtp": bool(inc.get("notificado_smtp", False)),
                    "estado": inc.get("estado", "ACTIVO"),
                    "atendido_por_nombre": inc.get("atendido_por_nombre") or "--",
                    "fecha_atencion_cl": att_cl,
                    "nota_atencion": inc.get("nota_atencion", ""),
                }
            )

        temps = [r["temperatura"] for r in registros]
        total_regs = len(registros)
        normales = sum(1 for r in registros if r["evento"] == "NORMAL")
        cumplimiento_pct = round((normales / total_regs) * 100, 1) if total_regs else 100.0

        resumen = {
            "total_registros": total_regs,
            "total_incidentes": len(incidentes_serializados),
            "incidentes_corte_220v": sum(
                1 for i in incidentes_serializados if i["tipo_alerta"] == "CORTE_220V"
            ),
            "incidentes_termicos": sum(
                1 for i in incidentes_serializados if i["tipo_alerta"] == "TEMP_CRITICA"
            ),
            "incidentes_atendidos": sum(
                1 for i in incidentes_serializados if i["estado"] == "ATENDIDO"
            ),
            "min_temp": round(min(temps), 1) if temps else None,
            "max_temp": round(max(temps), 1) if temps else None,
            "avg_temp": round(sum(temps) / len(temps), 1) if temps else None,
            "cumplimiento_pct": cumplimiento_pct,
        }

        return {
            "equipo": {
                "codigo_equipo": equipo["codigo_equipo"],
                "nombre": equipo.get("nombre", equipo["codigo_equipo"]),
                "ubicacion": equipo.get("ubicacion", ""),
                "temp_min": round(float(equipo.get("temp_min", 2.0)), 2),
                "temp_max": round(float(equipo.get("temp_max", 8.0)), 2),
            },
            "filtros": {
                "desde": parsed["desde_date"].isoformat() if parsed["desde_date"] else "",
                "hasta": parsed["hasta_date"].isoformat() if parsed["hasta_date"] else "",
                "hora_desde": parsed["hora_desde"].strftime("%H:%M") if parsed["hora_desde"] else "",
                "hora_hasta": parsed["hora_hasta"].strftime("%H:%M") if parsed["hora_hasta"] else "",
                "event_filter": filter_mode,
                "event_filter_label": EVENT_FILTER_LABELS[filter_mode],
            },
            "resumen": resumen,
            "registros": registros,
            "incidentes": incidentes_serializados,
        }

    def export_csv(
        self,
        *,
        desde: str | None = None,
        hasta: str | None = None,
        hora_desde: str | None = None,
        hora_hasta: str | None = None,
        event_filter: str = "ALL",
        actor_user: dict[str, Any],
    ) -> tuple[bytes, str]:
        """Genera CSV UTF-8 (BOM) con columnas separadas Fecha y Hora para filtrar en Excel."""
        data = self.query_audit_log(
            desde=desde,
            hasta=hasta,
            hora_desde=hora_desde,
            hora_hasta=hora_hasta,
            event_filter=event_filter,
            limit=5000,
        )
        if not data["registros"]:
            raise DomainValidationError(
                "No existen registros para el filtro seleccionado para exportar."
            )

        buffer = io.StringIO()
        writer = csv.writer(buffer, delimiter=";", quoting=csv.QUOTE_MINIMAL)

        # Columnas Fecha y Hora separadas + saneamiento anti CSV Injection (OWASP A03)
        writer.writerow(
            [
                "Fecha",
                "Hora",
                "Equipo",
                "Temperatura (°C)",
                "Suministro Eléctrico",
                "Nivel Evento",
                "Detalle / Estado",
            ]
        )

        for row in data["registros"]:
            writer.writerow(
                [
                    sanitize_csv_cell(row["fecha_cl"]),
                    sanitize_csv_cell(row["hora_cl"]),
                    sanitize_csv_cell(row["codigo_equipo"]),
                    sanitize_csv_cell(f"{row['temperatura']:.2f}"),
                    sanitize_csv_cell(row["suministro_label"]),
                    sanitize_csv_cell(row["evento"]),
                    sanitize_csv_cell(row["descripcion_evento"]),
                ]
            )

        date_tag = datetime.now(CHILE_TZ).strftime("%Y%m%d_%H%M")
        filename = f"SensIce_Registro_{data['equipo']['codigo_equipo']}_{date_tag}.csv"
        security_logger.info(
            "Usuario %s exportó CSV (%d registros, filtro=%s).",
            actor_user["email"],
            len(data["registros"]),
            data["filtros"]["event_filter"],
        )
        return ("\ufeff" + buffer.getvalue()).encode("utf-8"), filename

    def export_pdf(
        self,
        *,
        desde: str | None = None,
        hasta: str | None = None,
        hora_desde: str | None = None,
        hora_hasta: str | None = None,
        event_filter: str = "ALL",
        actor_user: dict[str, Any],
    ) -> tuple[bytes, str]:
        """Compila reporte PDF técnico limpio respetando exactamente los filtros de fecha, hora y evento."""
        data = self.query_audit_log(
            desde=desde,
            hasta=hasta,
            hora_desde=hora_desde,
            hora_hasta=hora_hasta,
            event_filter=event_filter,
            limit=1500,
        )
        if not data["registros"]:
            raise DomainValidationError(
                "No existen registros para el filtro seleccionado para exportar."
            )

        equipo = data["equipo"]
        resumen = data["resumen"]
        filtros = data["filtros"]

        rango_fecha = (
            f"{filtros['desde'] or 'Inicio'} al {filtros['hasta'] or 'Actualidad'}"
        )
        if filtros["hora_desde"] or filtros["hora_hasta"]:
            rango_hora = f"{filtros['hora_desde'] or '00:00'} a {filtros['hora_hasta'] or '23:59'} hrs"
        else:
            rango_hora = "Todo el día (00:00 a 23:59 hrs)"

        _, _, emision_cl = _format_chile_parts(datetime.now(timezone.utc))

        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=letter,
            leftMargin=1.5 * cm,
            rightMargin=1.5 * cm,
            topMargin=1.5 * cm,
            bottomMargin=1.5 * cm,
            title=f"SensIce — Reporte de Registro Térmico ({equipo['codigo_equipo']})",
            author=actor_user["nombre"],
        )

        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            "SensIceTitle",
            parent=styles["Heading1"],
            fontSize=15,
            leading=19,
            textColor=colors.HexColor("#0f2942"),
            spaceAfter=2,
        )
        subtitle_style = ParagraphStyle(
            "SensIceSubtitle",
            parent=styles["Normal"],
            fontSize=9.5,
            textColor=colors.HexColor("#475569"),
            spaceAfter=6,
        )
        section_style = ParagraphStyle(
            "SensIceSection",
            parent=styles["Heading2"],
            fontSize=11,
            textColor=colors.HexColor("#0f2942"),
            spaceBefore=10,
            spaceAfter=6,
        )
        cell_style = ParagraphStyle(
            "SensIceCell",
            parent=styles["Normal"],
            fontSize=7.8,
            leading=10,
            textColor=colors.HexColor("#0f172a"),
        )
        small_muted = ParagraphStyle(
            "SensIceMuted",
            parent=styles["Normal"],
            fontSize=7.8,
            leading=10,
            textColor=colors.HexColor("#64748b"),
        )

        story: list[Any] = []

        # Encabezado limpio con ícono oficial SensIce (sin menciones legales ni nombres comerciales externos)
        icon_path = Path(settings.BASE_DIR) / "static" / "img" / "sensice-icon.png"
        header_text = [
            Paragraph("SensIce — Reporte de Registro Térmico", title_style),
            Paragraph(
                f"Monitoreo de Cadena de Frío · Equipo: <b>{equipo['nombre']} ({equipo['codigo_equipo']})</b>",
                subtitle_style,
            ),
        ]
        if icon_path.exists():
            logo_img = RLImage(str(icon_path), width=1.45 * cm, height=1.45 * cm)
            header_table = Table([[logo_img, header_text]], colWidths=[1.8 * cm, 16.7 * cm])
            header_table.setStyle(
                TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("LEFTPADDING", (0, 0), (-1, -1), 0),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                        ("LINEBELOW", (0, 0), (-1, -1), 1.2, colors.HexColor("#00a8e8")),
                    ]
                )
            )
            story.append(header_table)
        else:
            story.extend(header_text)

        story.append(Spacer(1, 0.3 * cm))

        # Metadatos y Resumen del Filtro Aplicado
        meta_rows = [
            [
                Paragraph(f"<b>Filtro de eventos:</b> {filtros['event_filter_label']}", cell_style),
                Paragraph(f"<b>Generado por:</b> {actor_user['nombre']} ({actor_user['rol']})", cell_style),
            ],
            [
                Paragraph(f"<b>Rango de fechas:</b> {rango_fecha}", cell_style),
                Paragraph(f"<b>Fecha emisión (Chile):</b> {emision_cl}", cell_style),
            ],
            [
                Paragraph(f"<b>Franja horaria:</b> {rango_hora}", cell_style),
                Paragraph(
                    f"<b>Umbral configurado:</b> {equipo['temp_min']:.1f} °C a {equipo['temp_max']:.1f} °C",
                    cell_style,
                ),
            ],
            [
                Paragraph(
                    f"<b>Rango observado:</b> Mín {resumen['min_temp']} °C · Prom {resumen['avg_temp']} °C · Máx {resumen['max_temp']} °C",
                    cell_style,
                ),
                Paragraph(
                    f"<b>Registros incluidos:</b> {resumen['total_registros']} "
                    f"(Incidentes críticos en selección: {resumen['total_incidentes']})",
                    cell_style,
                ),
            ],
        ]
        meta_table = Table(meta_rows, colWidths=[9.25 * cm, 9.25 * cm])
        meta_table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#f1f6fa")),
                    ("BOX", (0, 0), (-1, -1), 0.7, colors.HexColor("#cbd5e1")),
                    ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#e2e8f0")),
                    ("TOPPADDING", (0, 0), (-1, -1), 5),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )
        story.append(meta_table)

        # Sección de Incidentes Críticos SOLO si el filtro NO es "NORMAL" y existen incidentes
        show_incidents = filtros["event_filter"] != "NORMAL" and bool(data["incidentes"])
        if show_incidents:
            story.append(Paragraph("1. Resumen de Incidentes Críticos", section_style))
            inc_rows = [
                [
                    Paragraph("<b>Fecha y Hora</b>", cell_style),
                    Paragraph("<b>Tipo Alerta</b>", cell_style),
                    Paragraph("<b>Temp.</b>", cell_style),
                    Paragraph("<b>Correo</b>", cell_style),
                    Paragraph("<b>Estado / Atención</b>", cell_style),
                ]
            ]
            for inc in data["incidentes"][:40]:
                tipo_txt = (
                    "Corte Eléctrico 220V"
                    if inc["tipo_alerta"] == "CORTE_220V"
                    else "Ruptura Cadena Frío"
                )
                atencion_txt = (
                    f"ATENDIDO ({inc['atendido_por_nombre']})"
                    if inc["estado"] == "ATENDIDO"
                    else "ACTIVO (Pendiente)"
                )
                if inc["nota_atencion"]:
                    atencion_txt += f" — {inc['nota_atencion']}"
                inc_rows.append(
                    [
                        Paragraph(inc["fecha_hora_cl"], cell_style),
                        Paragraph(tipo_txt, cell_style),
                        Paragraph(f"{inc['temperatura_registrada']:.1f} °C", cell_style),
                        Paragraph("Enviado" if inc["notificado_smtp"] else "No", cell_style),
                        Paragraph(atencion_txt, cell_style),
                    ]
                )
            inc_table = Table(
                inc_rows, colWidths=[3.2 * cm, 3.4 * cm, 1.8 * cm, 1.8 * cm, 8.3 * cm], repeatRows=1
            )
            inc_table.setStyle(
                TableStyle(
                    [
                        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#991b1b")),
                        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                        ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#fca5a5")),
                        ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#fef2f2")),
                        ("VALIGN", (0, 0), (-1, -1), "TOP"),
                        ("TOPPADDING", (0, 0), (-1, -1), 4),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ]
                )
            )
            story.append(inc_table)

        # Sección principal: Listado cronológico filtrado exactamente según selección del usuario
        sec_num = "2." if show_incidents else "1."
        story.append(
            Paragraph(
                f"{sec_num} Detalle de Mediciones ({filtros['event_filter_label']})",
                section_style,
            )
        )

        log_rows = [
            [
                Paragraph("<b>Fecha</b>", cell_style),
                Paragraph("<b>Hora</b>", cell_style),
                Paragraph("<b>Equipo</b>", cell_style),
                Paragraph("<b>Temp.</b>", cell_style),
                Paragraph("<b>Suministro</b>", cell_style),
                Paragraph("<b>Evento / Estado</b>", cell_style),
            ]
        ]
        row_styles: list[tuple] = [
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f2942")),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]

        for idx, row in enumerate(data["registros"], start=1):
            log_rows.append(
                [
                    Paragraph(row["fecha_cl"], cell_style),
                    Paragraph(row["hora_cl"], cell_style),
                    Paragraph(row["codigo_equipo"], cell_style),
                    Paragraph(f"{row['temperatura']:.1f} °C", cell_style),
                    Paragraph(row["suministro_label"], cell_style),
                    Paragraph(row["descripcion_evento"], cell_style),
                ]
            )
            if row["evento"] == "CRITICO":
                row_styles.append(("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#fee2e2")))
            elif row["evento"] == "PREVENTIVO":
                row_styles.append(("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#fef3c7")))
            elif idx % 2 == 0:
                row_styles.append(("BACKGROUND", (0, idx), (-1, idx), colors.HexColor("#f8fafc")))

        log_table = Table(
            log_rows,
            colWidths=[2.1 * cm, 1.8 * cm, 2.5 * cm, 1.7 * cm, 3.6 * cm, 6.8 * cm],
            repeatRows=1,
        )
        log_table.setStyle(TableStyle(row_styles))
        story.append(log_table)

        story.append(Spacer(1, 0.45 * cm))
        story.append(
            Paragraph(
                "Reporte generado automáticamente por SensIce — Monitoreo de Cadena de Frío.",
                small_muted,
            )
        )

        doc.build(story)
        pdf_bytes = buffer.getvalue()
        buffer.close()

        date_tag = datetime.now(CHILE_TZ).strftime("%Y%m%d_%H%M")
        filename = f"SensIce_Reporte_{equipo['codigo_equipo']}_{date_tag}.pdf"
        security_logger.info(
            "Usuario %s exportó PDF (%d registros, filtro=%s).",
            actor_user["email"],
            len(data["registros"]),
            filtros["event_filter"],
        )
        return pdf_bytes, filename
