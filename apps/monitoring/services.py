"""
Motor de Ingesta de Telemetría IoT y Alertas Tempranas (HU05, HU06, HU08 / DS01 / BPMN-01).

Reglas de negocio oficiales:
1. El timestamp oficial SIEMPRE lo genera el servidor en UTC.
2. Toda lectura válida se persiste en lecturas_termicas (append-only).
3. Prioridad 1 — Corte Eléctrico (CORTE_220V): alerta inmediata (HTTP 201), sin esperar 2da lectura.
4. Prioridad 2 — Desviación Térmica (filtro anti-falsas alarmas):
   - 1ra lectura fuera de [temp_min, temp_max] -> estado PREVENTIVO (HTTP 200, sin correo).
   - 2da lectura consecutiva fuera de rango   -> estado CRITICO (HTTP 201, incidente + correo SMTP < 60s).
5. Operación normal -> estado OPTIMO (HTTP 200).
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from bson import ObjectId
from django.conf import settings
from django.template.loader import render_to_string

from apps.accounts.repositories import UsuarioRepository
from apps.inventory.repositories import InsumoRepository
from apps.monitoring.repositories import (
    EquipoRepository,
    IncidenteRepository,
    LecturaRepository,
)
from core.exceptions import DomainValidationError, ResourceNotFoundError
from core.notifications.smtp_service import SmtpNotificationService
from core.security.validators import validate_temperature_range

app_logger = logging.getLogger("sensice.app")
security_logger = logging.getLogger("sensice.security")

CHILE_TZ = ZoneInfo("America/Santiago")


def format_chile_timestamp(dt: datetime) -> str:
    """Formatea un datetime UTC a hora oficial de Chile para correos y reportes."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(CHILE_TZ).strftime("%d-%m-%Y %H:%M:%S (Chile)")


def serialize_incident(doc: dict[str, Any]) -> dict[str, Any]:
    ts = doc.get("timestamp")
    fecha_atencion = doc.get("fecha_atencion")
    return {
        "id": str(doc["_id"]),
        "equipo_id": str(doc["equipo_id"]),
        "lectura_id": str(doc["lectura_id"]),
        "timestamp": ts.isoformat() if isinstance(ts, datetime) else None,
        "tipo_alerta": doc["tipo_alerta"],
        "temperatura_registrada": doc.get("temperatura_registrada"),
        "notificado_smtp": bool(doc.get("notificado_smtp", False)),
        "intentos_smtp": int(doc.get("intentos_smtp", 0)),
        "estado": doc["estado"],
        "atendido_por_nombre": doc.get("atendido_por_nombre"),
        "fecha_atencion": (
            fecha_atencion.isoformat() if isinstance(fecha_atencion, datetime) else None
        ),
        "nota_atencion": doc.get("nota_atencion", ""),
    }


class TelemetryAndAlertService:
    """Orquesta la ingesta de telemetría, evaluación térmica/eléctrica y despacho SMTP."""

    def __init__(
        self,
        *,
        equipo_repo: EquipoRepository | None = None,
        lectura_repo: LecturaRepository | None = None,
        incidente_repo: IncidenteRepository | None = None,
        usuario_repo: UsuarioRepository | None = None,
        insumo_repo: InsumoRepository | None = None,
    ) -> None:
        self.equipo_repo = equipo_repo or EquipoRepository()
        self.lectura_repo = lectura_repo or LecturaRepository()
        self.incidente_repo = incidente_repo or IncidenteRepository()
        self.usuario_repo = usuario_repo or UsuarioRepository()
        self.insumo_repo = insumo_repo or InsumoRepository()

    @staticmethod
    def _is_out_of_range(temperatura: float, temp_min: float, temp_max: float) -> bool:
        return temperatura < temp_min or temperatura > temp_max

    def _build_alert_email(
        self,
        *,
        tipo_alerta: str,
        equipo: dict[str, Any],
        temperatura: float,
        server_ts: datetime,
        insumos_activos: list[dict[str, Any]],
    ) -> tuple[str, str, str]:
        clinic_name = settings.SENSICE["CLINIC_NAME"]
        fecha_chile = format_chile_timestamp(server_ts)
        temp_min = float(equipo["temp_min"])
        temp_max = float(equipo["temp_max"])
        valor_en_riesgo = sum(
            int(item.get("stock", 0)) * int(item.get("precio_unitario", 0))
            for item in insumos_activos
        )

        context = {
            "clinic_name": clinic_name,
            "codigo_equipo": equipo["codigo_equipo"],
            "nombre_equipo": equipo.get("nombre", equipo["codigo_equipo"]),
            "ubicacion": equipo.get("ubicacion", clinic_name),
            "temperatura": f"{temperatura:.1f}",
            "temp_min": f"{temp_min:.1f}",
            "temp_max": f"{temp_max:.1f}",
            "fecha_chile": fecha_chile,
            "insumos_count": len(insumos_activos),
            "insumos_resumen": [
                f"{item['nombre']} ({item['stock']} unid.)" for item in insumos_activos[:6]
            ],
            "valor_en_riesgo": f"${valor_en_riesgo:,.0f}".replace(",", "."),
        }

        if tipo_alerta == "CORTE_220V":
            subject = f"[EMERGENCIA CORTE DE LUZ] {equipo['codigo_equipo']} — {clinic_name}"
            plain = (
                f"ALERTA CRITICA DE CORTE DE SUMINISTRO ELECTRICO ({clinic_name})\n"
                f"Equipo: {context['nombre_equipo']} ({equipo['codigo_equipo']})\n"
                f"Ubicación: {context['ubicacion']}\n"
                f"Fecha/Hora oficial: {fecha_chile}\n"
                f"Temperatura actual: {context['temperatura']} °C\n"
                f"Estado eléctrico: BATERIA DE RESPALDO (CORTE 220V)\n"
                f"Insumos refrigerados: {context['insumos_count']} (valor aprox. {context['valor_en_riesgo']} CLP)\n\n"
                "Acción inmediata: activar protocolo de contingencia eléctrica y confirmar atención en SensIce."
            )
            html = render_to_string("emails/alert_power_cut.html", context)
        else:
            subject = (
                f"[ALERTA CADENA DE FRIO] {context['temperatura']} °C en "
                f"{equipo['codigo_equipo']} — {clinic_name}"
            )
            plain = (
                f"ALERTA CRITICA DE RUPTURA DE CADENA DE FRIO ({clinic_name})\n"
                f"Confirmada tras 2 lecturas consecutivas fuera de umbral.\n"
                f"Equipo: {context['nombre_equipo']} ({equipo['codigo_equipo']})\n"
                f"Ubicación: {context['ubicacion']}\n"
                f"Fecha/Hora oficial: {fecha_chile}\n"
                f"Temperatura registrada: {context['temperatura']} °C "
                f"(Umbral permitido: {context['temp_min']} °C a {context['temp_max']} °C)\n"
                f"Insumos refrigerados: {context['insumos_count']} (valor aprox. {context['valor_en_riesgo']} CLP)\n\n"
                "Acción inmediata: revisar cierre de puerta/compresor y confirmar atención en SensIce."
            )
            html = render_to_string("emails/alert_temp_critical.html", context)

        return subject, plain, html

    def _dispatch_smtp_and_ack(
        self,
        *,
        incidente_id: ObjectId,
        recipients: list[str],
        subject: str,
        plain_body: str,
        html_body: str,
    ) -> tuple[bool, int]:
        sent, attempts = SmtpNotificationService.send_email(
            recipients=recipients,
            subject=subject,
            plain_body=plain_body,
            html_body=html_body,
            max_retries=2,
            retry_delay_seconds=2.0,
        )
        try:
            self.incidente_repo.registrar_resultado_smtp(
                incidente_id,
                notificado_smtp=sent,
                intentos_smtp=attempts,
            )
        except Exception as exc:
            app_logger.error(
                "No se pudo guardar acuse SMTP en incidente %s: %s",
                incidente_id,
                exc.__class__.__name__,
            )
        return sent, attempts

    def ingest_reading(
        self,
        *,
        equipo: dict[str, Any],
        temperatura: float,
        estado_energia: str,
        reported_equipment_code: str | None = None,
        dispatch_async: bool = True,
    ) -> dict[str, Any]:
        """Procesa una trama validada del nodo IoT y retorna respuesta estructurada + código HTTP."""
        if reported_equipment_code and reported_equipment_code != equipo["codigo_equipo"]:
            security_logger.warning(
                "Discrepancia de codigo_equipo en trama IoT: autenticado=%s reportado=%s",
                equipo["codigo_equipo"],
                reported_equipment_code,
            )
            raise DomainValidationError(
                "El codigo_equipo enviado no corresponde a la API Key autenticada."
            )

        equipo_id = equipo["_id"]
        temp_min = float(equipo["temp_min"])
        temp_max = float(equipo["temp_max"])
        server_ts = datetime.now(timezone.utc)

        # Consultar última lectura previa ANTES de insertar la nueva (filtro de 2 lecturas consecutivas)
        previous_readings = self.lectura_repo.get_latest(equipo_id, limit=1)
        prev = previous_readings[0] if previous_readings else None

        fuera_de_rango = self._is_out_of_range(temperatura, temp_min, temp_max)
        prev_fuera_de_rango = False
        if prev is not None:
            prev_temp = float(prev.get("temperatura", 0.0))
            prev_fuera_de_rango = (
                prev.get("evento") in {"PREVENTIVO", "CRITICO"}
                and self._is_out_of_range(prev_temp, temp_min, temp_max)
            )

        tipo_alerta: str | None = None
        if estado_energia == "CORTE_220V":
            # Prioridad 1 (HU05): corte eléctrico dispara alerta crítica inmediata
            evento = "CRITICO"
            estado_equipo = "CRITICO"
            tipo_alerta = "CORTE_220V"
            http_status = 201
        elif fuera_de_rango:
            if prev_fuera_de_rango:
                # Prioridad 2 (HU06): 2da lectura consecutiva fuera de rango -> alerta crítica
                evento = "CRITICO"
                estado_equipo = "CRITICO"
                tipo_alerta = "TEMP_CRITICA"
                http_status = 201
            else:
                # Filtro anti-falsas alarmas: 1ra lectura anómala -> PREVENTIVO sin correo
                evento = "PREVENTIVO"
                estado_equipo = "PREVENTIVO"
                http_status = 200
        else:
            evento = "NORMAL"
            estado_equipo = "OPTIMO"
            http_status = 200

        # Persistencia append-only con marca temporal oficial del servidor
        lectura_id = self.lectura_repo.record_reading(
            equipo_id=equipo_id,
            temperatura=temperatura,
            estado_energia=estado_energia,
            evento=evento,
            timestamp=server_ts,
        )
        self.equipo_repo.update_state(equipo_id, estado_equipo)

        incidente_payload: dict[str, Any] | None = None
        smtp_dispatched: bool | None = None

        if tipo_alerta is not None:
            active_users = self.usuario_repo.list_active_alert_recipients()
            recipient_ids = [u["_id"] for u in active_users]
            recipient_emails = [u["email"] for u in active_users]

            incidente_id = self.incidente_repo.create_incident(
                equipo_id=equipo_id,
                lectura_id=lectura_id,
                usuarios_notificados=recipient_ids,
                tipo_alerta=tipo_alerta,
                temperatura_registrada=temperatura,
                notificado_smtp=False,
                intentos_smtp=0,
                timestamp=server_ts,
            )

            insumos_activos = self.insumo_repo.list_active_by_equipment(equipo_id)
            subject, plain_body, html_body = self._build_alert_email(
                tipo_alerta=tipo_alerta,
                equipo=equipo,
                temperatura=temperatura,
                server_ts=server_ts,
                insumos_activos=insumos_activos,
            )

            if dispatch_async:
                worker = threading.Thread(
                    target=self._dispatch_smtp_and_ack,
                    kwargs={
                        "incidente_id": incidente_id,
                        "recipients": recipient_emails,
                        "subject": subject,
                        "plain_body": plain_body,
                        "html_body": html_body,
                    },
                    daemon=True,
                )
                worker.start()
            else:
                smtp_dispatched, _ = self._dispatch_smtp_and_ack(
                    incidente_id=incidente_id,
                    recipients=recipient_emails,
                    subject=subject,
                    plain_body=plain_body,
                    html_body=html_body,
                )

            saved_inc = self.incidente_repo.find_by_id(incidente_id)
            incidente_payload = serialize_incident(saved_inc)

            security_logger.warning(
                "ALERTA CRITICA (%s) en %s: temp=%.2f°C energia=%s destinatarios=%d",
                tipo_alerta,
                equipo["codigo_equipo"],
                temperatura,
                estado_energia,
                len(recipient_emails),
            )

        return {
            "http_status": http_status,
            "data": {
                "lectura_id": str(lectura_id),
                "codigo_equipo": equipo["codigo_equipo"],
                "timestamp": server_ts.isoformat(),
                "temperatura": round(float(temperatura), 2),
                "estado_energia": estado_energia,
                "evento": evento,
                "estado_equipo": estado_equipo,
                "alerta_activada": tipo_alerta is not None,
                "tipo_alerta": tipo_alerta,
                "incidente": incidente_payload,
                "smtp_notificado": smtp_dispatched,
            },
        }

    def list_active_incidents(self, codigo_equipo: str | None = None) -> list[dict[str, Any]]:
        code = codigo_equipo or settings.SENSICE["DEFAULT_EQUIPMENT_CODE"]
        equipo = self.equipo_repo.find_by_code(code)
        if not equipo:
            return []
        return [
            serialize_incident(doc)
            for doc in self.incidente_repo.get_active_incidents(equipo["_id"])
        ]

    def attend_incident(
        self,
        incidente_id: str,
        *,
        actor_user: dict[str, Any],
        nota_atencion: str = "",
    ) -> dict[str, Any]:
        inc = self.incidente_repo.find_by_id(incidente_id)
        if not inc:
            raise ResourceNotFoundError("El incidente indicado no existe.")

        if inc["estado"] != "ACTIVO":
            raise DomainValidationError("Este incidente ya fue marcado como atendido anteriormente.")

        updated = self.incidente_repo.marcar_atendido(
            inc["_id"],
            usuario_id=ObjectId(actor_user["id"]),
            usuario_nombre=actor_user["nombre"],
            nota_atencion=nota_atencion,
        )
        if not updated:
            raise DomainValidationError("No fue posible confirmar la atención del incidente.")

        security_logger.info(
            "Incidente %s marcado ATENDIDO por %s (%s).",
            incidente_id,
            actor_user["email"],
            actor_user["rol"],
        )
        return serialize_incident(self.incidente_repo.find_by_id(inc["_id"]))


def serialize_equipment(doc: dict[str, Any]) -> dict[str, Any]:
    umbral_en = doc.get("umbral_actualizado_en")
    return {
        "id": str(doc["_id"]),
        "codigo_equipo": doc["codigo_equipo"],
        "nombre": doc.get("nombre", doc["codigo_equipo"]),
        "ubicacion": doc.get("ubicacion", ""),
        "estado_actual": doc.get("estado_actual", "OPTIMO"),
        "temp_min": round(float(doc.get("temp_min", 2.0)), 2),
        "temp_max": round(float(doc.get("temp_max", 8.0)), 2),
        "umbral_actualizado_por_nombre": doc.get(
            "umbral_actualizado_por_nombre", "Configuración Inicial"
        ),
        "umbral_actualizado_en": (
            umbral_en.isoformat() if isinstance(umbral_en, datetime) else None
        ),
    }


def serialize_reading(doc: dict[str, Any]) -> dict[str, Any]:
    ts = doc.get("timestamp")
    return {
        "id": str(doc["_id"]),
        "timestamp": ts.isoformat() if isinstance(ts, datetime) else None,
        "temperatura": round(float(doc.get("temperatura", 0.0)), 2),
        "estado_energia": doc.get("estado_energia", "NORMAL"),
        "evento": doc.get("evento", "NORMAL"),
    }


class MonitorDashboardService:
    """Entrega la vista en tiempo real del Dashboard y ventanas temporales (HU02 / WF02)."""

    ALLOWED_WINDOWS = {"recent", "24h", "7d"}

    def __init__(
        self,
        *,
        equipo_repo: EquipoRepository | None = None,
        lectura_repo: LecturaRepository | None = None,
        incidente_repo: IncidenteRepository | None = None,
        insumo_repo: InsumoRepository | None = None,
    ) -> None:
        self.equipo_repo = equipo_repo or EquipoRepository()
        self.lectura_repo = lectura_repo or LecturaRepository()
        self.incidente_repo = incidente_repo or IncidenteRepository()
        self.insumo_repo = insumo_repo or InsumoRepository()

    def get_live_snapshot(
        self,
        *,
        window: str = "recent",
        codigo_equipo: str | None = None,
    ) -> dict[str, Any]:
        selected_window = window if window in self.ALLOWED_WINDOWS else "recent"
        code = codigo_equipo or settings.SENSICE["DEFAULT_EQUIPMENT_CODE"]
        equipo = self.equipo_repo.find_by_code(code)
        if not equipo:
            raise ResourceNotFoundError(
                f"El equipo '{code}' no está inicializado. Ejecuta seed_sensice."
            )

        equipo_id = equipo["_id"]
        now_utc = datetime.now(timezone.utc)

        if selected_window == "24h":
            raw_series = self.lectura_repo.find_by_date_range(
                equipo_id, start_utc=now_utc - timedelta(hours=24), limit=350
            )
        elif selected_window == "7d":
            raw_series = self.lectura_repo.find_by_date_range(
                equipo_id, start_utc=now_utc - timedelta(days=7), limit=600
            )
        else:
            raw_series = self.lectura_repo.get_latest(equipo_id, limit=36)

        latest_docs = self.lectura_repo.get_latest(equipo_id, limit=1)
        ultima_lectura = serialize_reading(latest_docs[0]) if latest_docs else None

        # Orden cronológico ascendente para Chart.js (izquierda -> derecha)
        ordered_series = [serialize_reading(doc) for doc in reversed(raw_series)]

        temps = [item["temperatura"] for item in ordered_series]
        stats = {
            "count": len(temps),
            "min_temp": round(min(temps), 1) if temps else None,
            "max_temp": round(max(temps), 1) if temps else None,
            "avg_temp": round(sum(temps) / len(temps), 1) if temps else None,
        }

        incidentes_activos = [
            serialize_incident(doc)
            for doc in self.incidente_repo.get_active_incidents(equipo_id)
        ]
        insumos_activos_count = self.insumo_repo.count(
            {"equipo_id": equipo_id, "activo": True}
        )

        return {
            "window": selected_window,
            "server_time": now_utc.isoformat(),
            "equipo": serialize_equipment(equipo),
            "ultima_lectura": ultima_lectura,
            "series": ordered_series,
            "stats": stats,
            "incidentes_activos": incidentes_activos,
            "insumos_activos_count": insumos_activos_count,
        }


class ThresholdService:
    """Configuración y auditoría de umbrales térmicos exclusiva del rol ADMIN (HU04 / RF06)."""

    def __init__(
        self,
        *,
        equipo_repo: EquipoRepository | None = None,
        lectura_repo: LecturaRepository | None = None,
    ) -> None:
        self.equipo_repo = equipo_repo or EquipoRepository()
        self.lectura_repo = lectura_repo or LecturaRepository()

    def get_thresholds(self, codigo_equipo: str | None = None) -> dict[str, Any]:
        code = codigo_equipo or settings.SENSICE["DEFAULT_EQUIPMENT_CODE"]
        equipo = self.equipo_repo.find_by_code(code)
        if not equipo:
            raise ResourceNotFoundError(f"El equipo '{code}' no existe.")
        return serialize_equipment(equipo)

    def update_thresholds(
        self,
        *,
        temp_min: float,
        temp_max: float,
        actor_admin: dict[str, Any],
        codigo_equipo: str | None = None,
    ) -> dict[str, Any]:
        min_val, max_val = validate_temperature_range(temp_min, temp_max)
        code = codigo_equipo or settings.SENSICE["DEFAULT_EQUIPMENT_CODE"]
        equipo = self.equipo_repo.find_by_code(code)
        if not equipo:
            raise ResourceNotFoundError(f"El equipo '{code}' no existe.")

        equipo_id = equipo["_id"]
        self.equipo_repo.update_thresholds(
            equipo_id,
            temp_min=min_val,
            temp_max=max_val,
            admin_id=ObjectId(actor_admin["id"]),
            admin_name=actor_admin["nombre"],
        )

        # Recalcular estado actual frente a los nuevos umbrales si existe última lectura sin corte 220V
        latest = self.lectura_repo.get_latest(equipo_id, limit=1)
        if latest and latest[0].get("estado_energia") != "CORTE_220V":
            last_temp = float(latest[0]["temperatura"])
            new_state = "PREVENTIVO" if (last_temp < min_val or last_temp > max_val) else "OPTIMO"
            self.equipo_repo.update_state(equipo_id, new_state)

        security_logger.info(
            "ADMIN %s actualizó umbrales de %s a [%.2f°C, %.2f°C].",
            actor_admin["email"],
            code,
            min_val,
            max_val,
        )
        return serialize_equipment(self.equipo_repo.find_by_id(equipo_id))
