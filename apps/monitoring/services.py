"""
Motor de Ingesta de Telemetría IoT y Alertas Tempranas.

Reglas de negocio oficiales:
1. El timestamp oficial SIEMPRE lo genera el servidor en UTC.
2. Toda lectura válida se persiste en lecturas_termicas (append-only).
3. Prioridad 1 — Corte Eléctrico (CORTE_220V): alerta inmediata (HTTP 201), sin esperar 2da lectura.
4. Prioridad 2 — Desviación Térmica (filtro anti-falsas alarmas):
   - 1ra lectura fuera de [temp_min, temp_max] -> estado PREVENTIVO (HTTP 200, sin correo).
   - 2da lectura consecutiva fuera de rango   -> estado CRITICO (HTTP 201, incidente + notificación por correo < 60s).
5. Operación normal -> estado OPTIMO (HTTP 200).
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any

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
from core.time_utils import format_chile_timestamp, to_utc_iso

app_logger = logging.getLogger("sensice.app")
security_logger = logging.getLogger("sensice.security")

THERMAL_EMAIL_ESCALATION_DELTA_C = 6.0
DEFAULT_OFFLINE_TIMEOUT_SECONDS = 60
MIN_OFFLINE_TIMEOUT_SECONDS = 30
MAX_OFFLINE_TIMEOUT_SECONDS = 3600
DEFAULT_TELEMETRY_INTERVAL_SECONDS = 20
MIN_TELEMETRY_INTERVAL_SECONDS = 5
MAX_TELEMETRY_INTERVAL_SECONDS = 1800
WATCHDOG_POLL_INTERVAL_SECONDS = 15

_watchdog_lock = threading.Lock()
_watchdog_started = False


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if not isinstance(dt, datetime):
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_elapsed_spanish(seconds: int) -> str:
    total = max(0, int(seconds))
    if total < 60:
        return f"{total} s"
    minutes, rem_s = divmod(total, 60)
    if minutes < 60:
        return f"{minutes} min {rem_s} s" if rem_s else f"{minutes} min"
    hours, rem_m = divmod(minutes, 60)
    return f"{hours} h {rem_m} min" if rem_m else f"{hours} h"


def serialize_incident(doc: dict[str, Any]) -> dict[str, Any]:
    temp_inicial = doc.get("temperatura_registrada")
    ultima_temp = doc.get("ultima_temperatura", temp_inicial)
    temp_extrema = doc.get("temp_extrema", temp_inicial)
    return {
        "id": str(doc["_id"]),
        "equipo_id": str(doc["equipo_id"]),
        "lectura_id": str(doc["lectura_id"]),
        "timestamp": to_utc_iso(doc.get("timestamp")),
        "ultima_actualizacion_en": to_utc_iso(
            doc.get("ultima_actualizacion_en") or doc.get("timestamp")
        ),
        "tipo_alerta": doc["tipo_alerta"],
        "direccion_termica": doc.get("direccion_termica"),
        "temperatura_registrada": temp_inicial,
        "ultima_temperatura": ultima_temp,
        "temp_extrema": temp_extrema,
        "lecturas_en_episodio": int(doc.get("lecturas_en_episodio", 1)),
        "notificado_smtp": bool(doc.get("notificado_smtp", False)),
        "intentos_smtp": int(doc.get("intentos_smtp", 0)),
        "estado": doc["estado"],
        "atendido_por_nombre": doc.get("atendido_por_nombre"),
        "fecha_atencion": to_utc_iso(doc.get("fecha_atencion")),
        "nota_atencion": doc.get("nota_atencion", ""),
    }


def consolidate_active_incidents(
    raw_docs: list[dict[str, Any]],
    *,
    temp_min: float = 2.0,
    temp_max: float = 8.0,
) -> list[dict[str, Any]]:
    """
    Agrupa incidentes ACTIVOS por tipo_alerta para mostrar siempre una única confirmación
    visual global por categoría (1 para TEMP_CRITICA y 1 para CORTE_220V), incluso si
    existieran registros históricos duplicados en base de datos.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for doc in raw_docs:
        tipo = doc.get("tipo_alerta", "TEMP_CRITICA")
        grouped.setdefault(tipo, []).append(doc)

    midpoint = (float(temp_min) + float(temp_max)) / 2.0
    consolidated: list[dict[str, Any]] = []

    for tipo in ("CORTE_220V", "TEMP_CRITICA"):
        docs = grouped.pop(tipo, [])
        if not docs:
            continue
        latest = docs[0]  # Ya vienen ordenados DESC por timestamp
        oldest = docs[-1]
        base = serialize_incident(latest)

        total_lecturas = sum(int(d.get("lecturas_en_episodio", 1)) for d in docs)
        candidate_temps = [
            float(d.get("temp_extrema", d.get("temperatura_registrada", 0.0))) for d in docs
        ]
        extrema = max(candidate_temps, key=lambda t: abs(t - midpoint))

        base["timestamp"] = to_utc_iso(oldest.get("timestamp"))
        base["temperatura_registrada"] = oldest.get("temperatura_registrada")
        base["ultima_temperatura"] = latest.get(
            "ultima_temperatura", latest.get("temperatura_registrada")
        )
        base["temp_extrema"] = round(extrema, 2)
        base["lecturas_en_episodio"] = total_lecturas
        base["notificado_smtp"] = any(bool(d.get("notificado_smtp", False)) for d in docs)
        base["incidentes_agrupados"] = len(docs)
        consolidated.append(base)

    for docs in grouped.values():
        if docs:
            consolidated.append(serialize_incident(docs[0]))

    return consolidated


class TelemetryAndAlertService:
    """Orquesta la ingesta de telemetría, evaluación térmica/eléctrica y despacho de alertas por correo."""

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

    @staticmethod
    def _thermal_direction(temperatura: float, temp_min: float, temp_max: float) -> str | None:
        if temperatura > temp_max:
            return "ALTA"
        if temperatura < temp_min:
            return "BAJA"
        return None

    def _build_alert_email(
        self,
        *,
        tipo_alerta: str,
        equipo: dict[str, Any],
        temperatura: float,
        server_ts: datetime,
        insumos_activos: list[dict[str, Any]],
        es_escalamiento: bool = False,
        temp_aviso_anterior: float | None = None,
    ) -> tuple[str, str, str]:
        clinic_name = settings.SENSICE["CLINIC_NAME"]
        fecha_chile = format_chile_timestamp(server_ts)
        temp_min = float(equipo["temp_min"])
        temp_max = float(equipo["temp_max"])
        valor_en_riesgo = sum(
            int(item.get("stock", 0)) * int(item.get("precio_unitario", 0))
            for item in insumos_activos
        )
        direccion = self._thermal_direction(temperatura, temp_min, temp_max)
        tipo_desviacion = (
            "Descenso bajo límite mínimo (riesgo de congelamiento)"
            if direccion == "BAJA"
            else "Alza térmica sobre límite máximo"
        )
        variacion_delta = (
            f"{abs(temperatura - temp_aviso_anterior):.1f}"
            if temp_aviso_anterior is not None
            else "0.0"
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
            "es_escalamiento": es_escalamiento,
            "tipo_desviacion": tipo_desviacion,
            "tipo_desviacion_lower": tipo_desviacion.lower(),
            "temp_aviso_anterior": f"{temp_aviso_anterior:.1f}" if temp_aviso_anterior is not None else "",
            "variacion_delta": variacion_delta,
        }

        if tipo_alerta == "CORTE_220V":
            subject = f"[EMERGENCIA CORTE DE LUZ] {context['nombre_equipo']} — {clinic_name}"
            plain = (
                f"ALERTA CRITICA DE CORTE DE SUMINISTRO ELECTRICO ({clinic_name})\n"
                f"Equipo: {context['nombre_equipo']}\n"
                f"Ubicación: {context['ubicacion']}\n"
                f"Fecha/Hora oficial: {fecha_chile}\n"
                f"Temperatura actual: {context['temperatura']} °C\n"
                f"Estado eléctrico: BATERIA DE RESPALDO (CORTE 220V)\n"
                f"Insumos refrigerados: {context['insumos_count']} (valor aprox. {context['valor_en_riesgo']} CLP)\n\n"
                "Acción inmediata: activar protocolo de contingencia eléctrica y confirmar atención en SensIce."
            )
            html = render_to_string("emails/alert_power_cut.html", context)
        elif tipo_alerta == "TEMP_RECUPERADA":
            subject = (
                f"[NORMALIZADO] {context['temperatura']} °C en "
                f"{context['nombre_equipo']} — {clinic_name}"
            )
            plain = (
                f"NORMALIZACION DE TEMPERATURA ({clinic_name})\n"
                f"Equipo: {context['nombre_equipo']}\n"
                f"Ubicación: {context['ubicacion']}\n"
                f"Fecha/Hora oficial: {fecha_chile}\n"
                f"Temperatura actual: {context['temperatura']} °C "
                f"(Rango óptimo: {context['temp_min']} °C a {context['temp_max']} °C)\n\n"
                "La temperatura regresó dentro del rango seguro y el episodio térmico fue normalizado."
            )
            html = render_to_string("emails/alert_temp_recovered.html", context)
        elif tipo_alerta == "ENERGIA_RESTAURADA":
            subject = f"[ENERGIA RESTAURADA 220V] {context['nombre_equipo']} — {clinic_name}"
            plain = (
                f"SUMINISTRO ELECTRICO 220V RESTAURADO ({clinic_name})\n"
                f"Equipo: {context['nombre_equipo']}\n"
                f"Ubicación: {context['ubicacion']}\n"
                f"Fecha/Hora oficial: {fecha_chile}\n"
                f"Temperatura actual: {context['temperatura']} °C "
                f"(Rango: {context['temp_min']} °C a {context['temp_max']} °C)\n"
            )
            html = render_to_string("emails/alert_power_restored.html", context)
        else:
            prefix = "[ESCALAMIENTO ±6 °C]" if es_escalamiento else "[ALERTA CADENA DE FRIO]"
            subject = (
                f"{prefix} {context['temperatura']} °C en "
                f"{context['nombre_equipo']} — {clinic_name}"
            )
            plain = (
                f"ALERTA CRITICA DE RUPTURA DE CADENA DE FRIO ({clinic_name})\n"
                f"Motivo: {tipo_desviacion}.\n"
                f"Equipo: {context['nombre_equipo']}\n"
                f"Ubicación: {context['ubicacion']}\n"
                f"Fecha/Hora oficial: {fecha_chile}\n"
                f"Temperatura registrada: {context['temperatura']} °C "
                f"(Umbral permitido: {context['temp_min']} °C a {context['temp_max']} °C)\n"
                f"Insumos refrigerados: {context['insumos_count']} (valor aprox. {context['valor_en_riesgo']} CLP)\n\n"
                "Política anti-spam: solo recibirás otro aviso si la temperatura varía >= 6,0 °C o al normalizarse."
            )
            html = render_to_string("emails/alert_temp_critical.html", context)

        return subject, plain, html

    def _dispatch_smtp_and_ack(
        self,
        *,
        incidente_id: ObjectId | None,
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
        if incidente_id is not None:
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

    def _send_notification(
        self,
        *,
        incidente_id: ObjectId | None,
        recipients: list[str],
        subject: str,
        plain_body: str,
        html_body: str,
        dispatch_async: bool,
    ) -> bool | None:
        if not recipients:
            return False
        if dispatch_async:
            worker = threading.Thread(
                target=self._dispatch_smtp_and_ack,
                kwargs={
                    "incidente_id": incidente_id,
                    "recipients": recipients,
                    "subject": subject,
                    "plain_body": plain_body,
                    "html_body": html_body,
                },
                daemon=True,
            )
            worker.start()
            return None

        sent, _ = self._dispatch_smtp_and_ack(
            incidente_id=incidente_id,
            recipients=recipients,
            subject=subject,
            plain_body=plain_body,
            html_body=html_body,
        )
        return sent

    def ingest_reading(
        self,
        *,
        equipo: dict[str, Any],
        temperatura: float,
        estado_energia: str,
        reported_equipment_code: str | None = None,
        dispatch_async: bool = True,
    ) -> dict[str, Any]:
        """Procesa una trama validada del nodo IoT con confirmación global única y anti-spam ±6 °C."""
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
        fresh_equipo = self.equipo_repo.find_by_id(equipo_id) or equipo
        temp_min = float(fresh_equipo["temp_min"])
        temp_max = float(fresh_equipo["temp_max"])
        server_ts = datetime.now(timezone.utc)

        alert_state = dict(fresh_equipo.get("estado_alertas") or {})
        termica_activa = bool(alert_state.get("termica_activa", False))
        termica_ultimo_correo_temp = alert_state.get("termica_ultimo_correo_temp")
        termica_direccion_prev = alert_state.get("termica_direccion")
        corte_220v_activo = bool(alert_state.get("corte_220v_activo", False))

        # Consultar última lectura previa ANTES de insertar la nueva (filtro de 2 lecturas consecutivas)
        previous_readings = self.lectura_repo.get_latest(equipo_id, limit=1)
        prev = previous_readings[0] if previous_readings else None

        fuera_de_rango = self._is_out_of_range(temperatura, temp_min, temp_max)
        direccion_actual = self._thermal_direction(temperatura, temp_min, temp_max)
        prev_fuera_de_rango = False
        if prev is not None:
            prev_temp = float(prev.get("temperatura", 0.0))
            prev_fuera_de_rango = (
                prev.get("evento") in {"PREVENTIVO", "CRITICO"}
                and self._is_out_of_range(prev_temp, temp_min, temp_max)
            )

        # Evaluación independiente de canal eléctrico (CORTE_220V) y canal térmico (TEMP_CRITICA)
        is_power_cut = estado_energia == "CORTE_220V"
        is_thermal_critical = fuera_de_rango and (prev_fuera_de_rango or termica_activa)
        is_thermal_preventive = fuera_de_rango and not is_thermal_critical

        if is_power_cut or is_thermal_critical:
            evento = "CRITICO"
            estado_equipo = "CRITICO"
            http_status = 201
        elif is_thermal_preventive:
            evento = "PREVENTIVO"
            estado_equipo = "PREVENTIVO"
            http_status = 200
        else:
            evento = "NORMAL"
            estado_equipo = "OPTIMO"
            http_status = 200

        # Persistencia append-only con marca temporal oficial UTC del servidor
        lectura_id = self.lectura_repo.record_reading(
            equipo_id=equipo_id,
            temperatura=temperatura,
            estado_energia=estado_energia,
            evento=evento,
            timestamp=server_ts,
        )
        self.equipo_repo.update_state(equipo_id, estado_equipo)

        # Registro de latido vivo y correo de reconexión si el nodo estaba en SIN_SENAL
        ConnectivityWatchdogService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            usuario_repo=self.usuario_repo,
        ).on_reading_received(
            fresh_equipo,
            temperatura=temperatura,
            server_ts=server_ts,
            dispatch_async=dispatch_async,
        )

        active_users = None
        insumos_activos = None

        def _get_recipients() -> tuple[list[ObjectId], list[str]]:
            nonlocal active_users
            if active_users is None:
                active_users = self.usuario_repo.list_active_alert_recipients()
            return [u["_id"] for u in active_users], [u["email"] for u in active_users]

        def _get_insumos() -> list[dict[str, Any]]:
            nonlocal insumos_activos
            if insumos_activos is None:
                insumos_activos = self.insumo_repo.list_active_by_equipment(equipo_id)
            return insumos_activos

        primary_tipo_alerta: str | None = None
        primary_incidente_id: ObjectId | None = None
        smtp_dispatched: bool | None = None
        alert_state_changed = False

        # --- Canal 1: Suministro Eléctrico 220V ---
        if is_power_cut:
            primary_tipo_alerta = "CORTE_220V"
            existing_power_inc = self.incidente_repo.get_active_by_type(equipo_id, "CORTE_220V")
            send_power_email = not corte_220v_activo

            if existing_power_inc is None and (send_power_email or not corte_220v_activo):
                recipient_ids, recipient_emails = _get_recipients()
                power_inc_id = self.incidente_repo.create_incident(
                    equipo_id=equipo_id,
                    lectura_id=lectura_id,
                    usuarios_notificados=recipient_ids,
                    tipo_alerta="CORTE_220V",
                    temperatura_registrada=temperatura,
                    notificado_smtp=False,
                    intentos_smtp=0,
                    timestamp=server_ts,
                )
            elif existing_power_inc is not None:
                power_inc_id = existing_power_inc["_id"]
                self.incidente_repo.actualizar_episodio_activo(
                    power_inc_id,
                    temperatura=temperatura,
                    temp_min=temp_min,
                    temp_max=temp_max,
                    timestamp=server_ts,
                )
            else:
                power_inc_id = None

            primary_incidente_id = power_inc_id

            if send_power_email:
                _, recipient_emails = _get_recipients()
                subject, plain_body, html_body = self._build_alert_email(
                    tipo_alerta="CORTE_220V",
                    equipo=fresh_equipo,
                    temperatura=temperatura,
                    server_ts=server_ts,
                    insumos_activos=_get_insumos(),
                )
                smtp_dispatched = self._send_notification(
                    incidente_id=power_inc_id,
                    recipients=recipient_emails,
                    subject=subject,
                    plain_body=plain_body,
                    html_body=html_body,
                    dispatch_async=dispatch_async,
                )
                alert_state["corte_220v_activo"] = True
                alert_state_changed = True
                security_logger.warning(
                    "ALERTA CRITICA (CORTE_220V) en %s: temp=%.2f°C energia=%s destinatarios=%d",
                    fresh_equipo["codigo_equipo"],
                    temperatura,
                    estado_energia,
                    len(recipient_emails),
                )
        elif corte_220v_activo:
            # Suministro 220V normalizado -> 1 solo correo de restauración eléctrica
            _, recipient_emails = _get_recipients()
            subject, plain_body, html_body = self._build_alert_email(
                tipo_alerta="ENERGIA_RESTAURADA",
                equipo=fresh_equipo,
                temperatura=temperatura,
                server_ts=server_ts,
                insumos_activos=_get_insumos(),
            )
            self._send_notification(
                incidente_id=None,
                recipients=recipient_emails,
                subject=subject,
                plain_body=plain_body,
                html_body=html_body,
                dispatch_async=dispatch_async,
            )
            alert_state["corte_220v_activo"] = False
            alert_state_changed = True
            security_logger.info(
                "ENERGIA RESTAURADA (220V) en %s: temp=%.2f°C destinatarios=%d",
                fresh_equipo["codigo_equipo"],
                temperatura,
                len(recipient_emails),
            )

        # --- Canal 2: Desviación Térmica (Confirmación única + escalamiento ±6 °C + recuperación OK) ---
        if is_thermal_critical:
            if primary_tipo_alerta is None:
                primary_tipo_alerta = "TEMP_CRITICA"

            es_inicio_episodio = not termica_activa
            es_escalamiento = False
            temp_ref_anterior: float | None = None
            if termica_activa and termica_ultimo_correo_temp is not None:
                temp_ref_anterior = float(termica_ultimo_correo_temp)
                if abs(temperatura - temp_ref_anterior) >= THERMAL_EMAIL_ESCALATION_DELTA_C:
                    es_escalamiento = True

            debe_enviar_correo_termico = es_inicio_episodio or es_escalamiento

            existing_temp_inc = self.incidente_repo.get_active_by_type(equipo_id, "TEMP_CRITICA")
            temp_inc_id: ObjectId | None = None

            if existing_temp_inc is not None:
                # Episodio visual único: actualiza métricas sin crear tarjetas repetidas
                temp_inc_id = existing_temp_inc["_id"]
                self.incidente_repo.actualizar_episodio_activo(
                    temp_inc_id,
                    temperatura=temperatura,
                    temp_min=temp_min,
                    temp_max=temp_max,
                    timestamp=server_ts,
                    direccion_termica=direccion_actual,
                )
            elif debe_enviar_correo_termico:
                # Crea 1 incidente global nuevo al iniciar episodio o al escalar ±6 °C tras confirmación previa
                recipient_ids, _ = _get_recipients()
                temp_inc_id = self.incidente_repo.create_incident(
                    equipo_id=equipo_id,
                    lectura_id=lectura_id,
                    usuarios_notificados=recipient_ids,
                    tipo_alerta="TEMP_CRITICA",
                    temperatura_registrada=temperatura,
                    notificado_smtp=False,
                    intentos_smtp=0,
                    timestamp=server_ts,
                    direccion_termica=direccion_actual,
                )

            if primary_incidente_id is None:
                primary_incidente_id = temp_inc_id

            if debe_enviar_correo_termico:
                _, recipient_emails = _get_recipients()
                subject, plain_body, html_body = self._build_alert_email(
                    tipo_alerta="TEMP_CRITICA",
                    equipo=fresh_equipo,
                    temperatura=temperatura,
                    server_ts=server_ts,
                    insumos_activos=_get_insumos(),
                    es_escalamiento=es_escalamiento,
                    temp_aviso_anterior=temp_ref_anterior,
                )
                sent_thermal = self._send_notification(
                    incidente_id=temp_inc_id,
                    recipients=recipient_emails,
                    subject=subject,
                    plain_body=plain_body,
                    html_body=html_body,
                    dispatch_async=dispatch_async,
                )
                if primary_tipo_alerta == "TEMP_CRITICA":
                    smtp_dispatched = sent_thermal

                alert_state["termica_activa"] = True
                alert_state["termica_direccion"] = direccion_actual
                alert_state["termica_ultimo_correo_temp"] = round(float(temperatura), 2)
                alert_state_changed = True
                security_logger.warning(
                    "ALERTA CRITICA (%s) en %s: temp=%.2f°C energia=%s destinatarios=%d",
                    "TEMP_ESCALAMIENTO_6C" if es_escalamiento else "TEMP_CRITICA",
                    fresh_equipo["codigo_equipo"],
                    temperatura,
                    estado_energia,
                    len(recipient_emails),
                )
            elif direccion_actual != termica_direccion_prev:
                alert_state["termica_direccion"] = direccion_actual
                alert_state_changed = True
        elif not fuera_de_rango and termica_activa:
            # Retorno a zona segura tras desviación térmica confirmada -> 1 solo correo OK
            _, recipient_emails = _get_recipients()
            subject, plain_body, html_body = self._build_alert_email(
                tipo_alerta="TEMP_RECUPERADA",
                equipo=fresh_equipo,
                temperatura=temperatura,
                server_ts=server_ts,
                insumos_activos=_get_insumos(),
            )
            sent_recovery = self._send_notification(
                incidente_id=None,
                recipients=recipient_emails,
                subject=subject,
                plain_body=plain_body,
                html_body=html_body,
                dispatch_async=dispatch_async,
            )
            smtp_dispatched = sent_recovery
            alert_state["termica_activa"] = False
            alert_state["termica_direccion"] = None
            alert_state["termica_ultimo_correo_temp"] = None
            alert_state_changed = True
            security_logger.info(
                "TEMPERATURA NORMALIZADA en %s: temp=%.2f°C destinatarios=%d",
                fresh_equipo["codigo_equipo"],
                temperatura,
                len(recipient_emails),
            )

        if alert_state_changed:
            self.equipo_repo.update_alert_state(equipo_id, alert_state)

        incidente_payload: dict[str, Any] | None = None
        if primary_incidente_id is not None:
            saved_inc = self.incidente_repo.find_by_id(primary_incidente_id)
            if saved_inc:
                incidente_payload = serialize_incident(saved_inc)

        con_cfg = fresh_equipo.get("conectividad") or {}
        intervalo_envio = int(
            con_cfg.get("intervalo_envio_segundos", DEFAULT_TELEMETRY_INTERVAL_SECONDS)
        )

        return {
            "http_status": http_status,
            "data": {
                "lectura_id": str(lectura_id),
                "codigo_equipo": fresh_equipo["codigo_equipo"],
                "intervalo_envio_segundos": intervalo_envio,
                "timestamp": to_utc_iso(server_ts),
                "temperatura": round(float(temperatura), 2),
                "estado_energia": estado_energia,
                "evento": evento,
                "estado_equipo": estado_equipo,
                "alerta_activada": primary_tipo_alerta is not None,
                "tipo_alerta": primary_tipo_alerta,
                "incidente": incidente_payload,
                "smtp_notificado": smtp_dispatched,
            },
        }

    def list_active_incidents(self, codigo_equipo: str | None = None) -> list[dict[str, Any]]:
        code = codigo_equipo or settings.SENSICE["DEFAULT_EQUIPMENT_CODE"]
        equipo = self.equipo_repo.find_by_code(code)
        if not equipo:
            return []
        return consolidate_active_incidents(
            self.incidente_repo.get_active_incidents(equipo["_id"]),
            temp_min=float(equipo.get("temp_min", 2.0)),
            temp_max=float(equipo.get("temp_max", 8.0)),
        )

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

        updated_count = self.incidente_repo.marcar_atendidos_por_tipo(
            inc["equipo_id"],
            inc["tipo_alerta"],
            usuario_id=ObjectId(actor_user["id"]),
            usuario_nombre=actor_user["nombre"],
            nota_atencion=nota_atencion,
        )
        if updated_count <= 0:
            raise DomainValidationError("No fue posible confirmar la atención del incidente.")

        security_logger.info(
            "Incidente %s (tipo=%s, agrupados=%d) marcado ATENDIDO por %s (%s).",
            incidente_id,
            inc["tipo_alerta"],
            updated_count,
            actor_user["email"],
            actor_user["rol"],
        )
        return serialize_incident(self.incidente_repo.find_by_id(inc["_id"]))


def serialize_equipment(doc: dict[str, Any]) -> dict[str, Any]:
    con = doc.get("conectividad") or {}
    timeout_seg = int(con.get("timeout_segundos", DEFAULT_OFFLINE_TIMEOUT_SECONDS))
    intervalo_seg = int(
        con.get("intervalo_envio_segundos", DEFAULT_TELEMETRY_INTERVAL_SECONDS)
    )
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
        "umbral_actualizado_en": to_utc_iso(doc.get("umbral_actualizado_en")),
        "conectividad_timeout_segundos": timeout_seg,
        "intervalo_envio_segundos": intervalo_seg,
        "modo_mantenimiento": bool(con.get("modo_mantenimiento", False)),
    }


class ConnectivityWatchdogService:
    """
    Supervisa el latido (heartbeat) del nodo Arduino UNO R4 WiFi para detectar caídas de
    Wi-Fi/Hotspot o apagado completo sin quedar pegado en la última temperatura conocida.
    """

    def __init__(
        self,
        *,
        equipo_repo: EquipoRepository | None = None,
        lectura_repo: LecturaRepository | None = None,
        usuario_repo: UsuarioRepository | None = None,
    ) -> None:
        self.equipo_repo = equipo_repo or EquipoRepository()
        self.lectura_repo = lectura_repo or LecturaRepository()
        self.usuario_repo = usuario_repo or UsuarioRepository()

    def _build_offline_email(
        self,
        *,
        equipo: dict[str, Any],
        ultima_comm_utc: datetime,
        ultima_temp: float | None,
        elapsed_seconds: int,
        timeout_segundos: int,
    ) -> tuple[str, str, str]:
        clinic_name = settings.SENSICE["CLINIC_NAME"]
        ultima_fecha_chile = format_chile_timestamp(ultima_comm_utc)
        temp_str = f"{ultima_temp:.1f}" if ultima_temp is not None else "--"
        tiempo_str = _format_elapsed_spanish(elapsed_seconds)
        context = {
            "clinic_name": clinic_name,
            "codigo_equipo": equipo["codigo_equipo"],
            "nombre_equipo": equipo.get("nombre", equipo["codigo_equipo"]),
            "ubicacion": equipo.get("ubicacion", clinic_name),
            "ultima_fecha_chile": ultima_fecha_chile,
            "ultima_temperatura": temp_str,
            "tiempo_sin_pulso": tiempo_str,
            "timeout_segundos": timeout_segundos,
        }
        subject = f"[SIN SEÑAL] {context['nombre_equipo']} dejó de reportar — {clinic_name}"
        plain = (
            f"ALERTA DE CONECTIVIDAD — NODO SIN SEÑAL ({clinic_name})\n"
            f"Equipo: {context['nombre_equipo']}\n"
            f"Última lectura recibida: {ultima_fecha_chile}\n"
            f"Última temperatura conocida: {temp_str} °C (NO corresponde al estado actual)\n"
            f"Tiempo sin reportar: {tiempo_str} (umbral configurado: {timeout_segundos} s)\n\n"
            "Causas probables: caída del Wi-Fi / Hotspot del celular o apagado total del nodo Arduino."
        )
        html = render_to_string("emails/alert_node_offline.html", context)
        return subject, plain, html

    def _build_online_email(
        self,
        *,
        equipo: dict[str, Any],
        temperatura: float,
        server_ts: datetime,
    ) -> tuple[str, str, str]:
        clinic_name = settings.SENSICE["CLINIC_NAME"]
        fecha_chile = format_chile_timestamp(server_ts)
        temp_min = float(equipo.get("temp_min", 2.0))
        temp_max = float(equipo.get("temp_max", 8.0))
        context = {
            "clinic_name": clinic_name,
            "codigo_equipo": equipo["codigo_equipo"],
            "nombre_equipo": equipo.get("nombre", equipo["codigo_equipo"]),
            "fecha_chile": fecha_chile,
            "temperatura": f"{temperatura:.1f}",
            "temp_min": f"{temp_min:.1f}",
            "temp_max": f"{temp_max:.1f}",
        }
        subject = f"[CONEXIÓN RESTAURADA] {context['nombre_equipo']} en línea — {clinic_name}"
        plain = (
            f"CONEXION RESTAURADA ({clinic_name})\n"
            f"Equipo: {context['nombre_equipo']}\n"
            f"Fecha/Hora oficial: {fecha_chile}\n"
            f"Temperatura actual: {context['temperatura']} °C "
            f"(Rango: {context['temp_min']} °C a {context['temp_max']} °C)\n"
        )
        html = render_to_string("emails/alert_node_online.html", context)
        return subject, plain, html

    def _dispatch_email(
        self,
        *,
        recipients: list[str],
        subject: str,
        plain_body: str,
        html_body: str,
        dispatch_async: bool,
    ) -> bool | None:
        if not recipients:
            return False
        if dispatch_async:
            worker = threading.Thread(
                target=SmtpNotificationService.send_email,
                kwargs={
                    "recipients": recipients,
                    "subject": subject,
                    "plain_body": plain_body,
                    "html_body": html_body,
                    "max_retries": 2,
                    "retry_delay_seconds": 2.0,
                },
                daemon=True,
            )
            worker.start()
            return None
        sent, _ = SmtpNotificationService.send_email(
            recipients=recipients,
            subject=subject,
            plain_body=plain_body,
            html_body=html_body,
            max_retries=2,
            retry_delay_seconds=2.0,
        )
        return sent

    def on_reading_received(
        self,
        equipo: dict[str, Any],
        *,
        temperatura: float,
        server_ts: datetime,
        dispatch_async: bool = True,
    ) -> bool:
        """Actualiza latido vivo; si estaba notificado como SIN_SENAL, despacha 1 correo de reconexión."""
        con = equipo.get("conectividad") or {}
        was_offline_notified = bool(con.get("sin_senal_notificado", False))
        modo_mantenimiento = bool(con.get("modo_mantenimiento", False))

        self.equipo_repo.record_heartbeat(
            equipo["_id"], timestamp=server_ts, temperatura=temperatura
        )

        if was_offline_notified and not modo_mantenimiento:
            active_users = self.usuario_repo.list_active_alert_recipients()
            recipient_emails = [u["email"] for u in active_users]
            subject, plain_body, html_body = self._build_online_email(
                equipo=equipo, temperatura=temperatura, server_ts=server_ts
            )
            self._dispatch_email(
                recipients=recipient_emails,
                subject=subject,
                plain_body=plain_body,
                html_body=html_body,
                dispatch_async=dispatch_async,
            )
            security_logger.info(
                "CONEXION RESTAURADA en %s: temp=%.2f°C destinatarios=%d",
                equipo["codigo_equipo"],
                temperatura,
                len(recipient_emails),
            )
            return True
        return False

    def evaluate_equipment(
        self,
        equipo: dict[str, Any],
        latest_reading: dict[str, Any] | None = None,
        *,
        now_utc: datetime | None = None,
        dispatch_async: bool = True,
    ) -> dict[str, Any]:
        """Evalúa conectividad en vivo y dispara 1 solo aviso/correo atómico si supera timeout_segundos."""
        now = _ensure_utc(now_utc) or datetime.now(timezone.utc)
        con = dict(equipo.get("conectividad") or {})
        timeout_segundos = int(con.get("timeout_segundos", DEFAULT_OFFLINE_TIMEOUT_SECONDS))
        intervalo_envio_segundos = int(
            con.get("intervalo_envio_segundos", DEFAULT_TELEMETRY_INTERVAL_SECONDS)
        )
        effective_timeout = max(timeout_segundos, intervalo_envio_segundos * 2 + 15)
        modo_mantenimiento = bool(con.get("modo_mantenimiento", False))

        if latest_reading is None:
            latest_docs = self.lectura_repo.get_latest(equipo["_id"], limit=1)
            latest_reading = latest_docs[0] if latest_docs else None

        ultima_comm = _ensure_utc(con.get("ultima_comunicacion_en"))
        if ultima_comm is None and latest_reading is not None:
            ultima_comm = _ensure_utc(latest_reading.get("timestamp"))

        ultima_temp = con.get("ultima_temperatura")
        if ultima_temp is None and latest_reading is not None:
            ultima_temp = round(float(latest_reading.get("temperatura", 0.0)), 2)

        if ultima_comm is None:
            return {
                "estado": "MANTENIMIENTO" if modo_mantenimiento else "ESPERANDO",
                "online": False,
                "timeout_segundos": timeout_segundos,
                "timeout_efectivo_segundos": effective_timeout,
                "intervalo_envio_segundos": intervalo_envio_segundos,
                "modo_mantenimiento": modo_mantenimiento,
                "ultima_comunicacion_en": None,
                "ultima_temperatura": None,
                "segundos_sin_pulso": None,
                "sin_senal_desde": None,
                "sin_senal_notificado": False,
                "sin_senal_confirmado": False,
                "sin_senal_confirmado_por": None,
                "mantenimiento_actualizado_por": con.get("mantenimiento_actualizado_por"),
                "mantenimiento_actualizado_en": to_utc_iso(con.get("mantenimiento_actualizado_en")),
            }

        elapsed = max(0, int((now - ultima_comm).total_seconds()))
        is_stale = elapsed >= effective_timeout

        if is_stale:
            if modo_mantenimiento:
                self.equipo_repo.claim_offline_transition(
                    equipo["_id"], sin_senal_desde=now, notify_email=False
                )
            else:
                claimed = self.equipo_repo.claim_offline_transition(
                    equipo["_id"], sin_senal_desde=now, notify_email=True
                )
                if claimed:
                    active_users = self.usuario_repo.list_active_alert_recipients()
                    recipient_emails = [u["email"] for u in active_users]
                    subject, plain_body, html_body = self._build_offline_email(
                        equipo=equipo,
                        ultima_comm_utc=ultima_comm,
                        ultima_temp=ultima_temp,
                        elapsed_seconds=elapsed,
                        timeout_segundos=effective_timeout,
                    )
                    self._dispatch_email(
                        recipients=recipient_emails,
                        subject=subject,
                        plain_body=plain_body,
                        html_body=html_body,
                        dispatch_async=dispatch_async,
                    )
                    security_logger.warning(
                        "NODO SIN SENAL en %s: sin pulsos hace %ds (umbral=%ds) destinatarios=%d",
                        equipo["codigo_equipo"],
                        elapsed,
                        effective_timeout,
                        len(recipient_emails),
                    )
            fresh = self.equipo_repo.find_by_id(equipo["_id"]) or equipo
            con = dict(fresh.get("conectividad") or con)

        estado = (
            "MANTENIMIENTO"
            if (is_stale and modo_mantenimiento)
            else ("SIN_SENAL" if is_stale else "ONLINE")
        )
        return {
            "estado": estado,
            "online": not is_stale,
            "timeout_segundos": timeout_segundos,
            "timeout_efectivo_segundos": effective_timeout,
            "intervalo_envio_segundos": intervalo_envio_segundos,
            "modo_mantenimiento": modo_mantenimiento,
            "ultima_comunicacion_en": to_utc_iso(ultima_comm),
            "ultima_temperatura": ultima_temp,
            "segundos_sin_pulso": elapsed,
            "sin_senal_desde": to_utc_iso(con.get("sin_senal_desde")) if is_stale else None,
            "sin_senal_notificado": bool(con.get("sin_senal_notificado", False)) if is_stale else False,
            "sin_senal_confirmado": bool(con.get("sin_senal_confirmado", False)) if is_stale else False,
            "sin_senal_confirmado_por": con.get("sin_senal_confirmado_por") if is_stale else None,
            "mantenimiento_actualizado_por": con.get("mantenimiento_actualizado_por"),
            "mantenimiento_actualizado_en": to_utc_iso(con.get("mantenimiento_actualizado_en")),
        }

    def acknowledge_offline(
        self, *, actor_user: dict[str, Any], codigo_equipo: str | None = None
    ) -> dict[str, Any]:
        equipo = self.equipo_repo.get_required_by_code(codigo_equipo)
        self.equipo_repo.acknowledge_offline(
            equipo["_id"], usuario_nombre=actor_user["nombre"]
        )
        security_logger.info(
            "Aviso SIN_SENAL de %s confirmado por %s (%s).",
            equipo["codigo_equipo"],
            actor_user["email"],
            actor_user["rol"],
        )
        refreshed = self.equipo_repo.find_by_id(equipo["_id"]) or equipo
        return self.evaluate_equipment(refreshed, dispatch_async=True)

    def update_settings(
        self,
        *,
        actor_admin: dict[str, Any],
        timeout_segundos: int | None = None,
        intervalo_envio_segundos: int | None = None,
        modo_mantenimiento: bool | None = None,
        codigo_equipo: str | None = None,
    ) -> dict[str, Any]:
        if timeout_segundos is not None:
            if (
                timeout_segundos < MIN_OFFLINE_TIMEOUT_SECONDS
                or timeout_segundos > MAX_OFFLINE_TIMEOUT_SECONDS
            ):
                raise DomainValidationError(
                    f"El tiempo sin señal debe estar entre {MIN_OFFLINE_TIMEOUT_SECONDS} y "
                    f"{MAX_OFFLINE_TIMEOUT_SECONDS} segundos."
                )

        if intervalo_envio_segundos is not None:
            if (
                intervalo_envio_segundos < MIN_TELEMETRY_INTERVAL_SECONDS
                or intervalo_envio_segundos > MAX_TELEMETRY_INTERVAL_SECONDS
            ):
                raise DomainValidationError(
                    f"La frecuencia de medición debe estar entre {MIN_TELEMETRY_INTERVAL_SECONDS} y "
                    f"{MAX_TELEMETRY_INTERVAL_SECONDS} segundos."
                )

        equipo = self.equipo_repo.get_required_by_code(codigo_equipo)
        self.equipo_repo.update_connectivity_settings(
            equipo["_id"],
            timeout_segundos=timeout_segundos,
            intervalo_envio_segundos=intervalo_envio_segundos,
            modo_mantenimiento=modo_mantenimiento,
            admin_name=actor_admin["nombre"],
        )
        security_logger.info(
            "ADMIN %s actualizó conectividad de %s (timeout=%s, intervalo_envio=%s, mantenimiento=%s).",
            actor_admin["email"],
            equipo["codigo_equipo"],
            timeout_segundos,
            intervalo_envio_segundos,
            modo_mantenimiento,
        )
        refreshed = self.equipo_repo.find_by_id(equipo["_id"]) or equipo
        return self.evaluate_equipment(refreshed, dispatch_async=True)

    def check_all_equipment(self, *, dispatch_async: bool = False) -> None:
        """Verifica todos los equipos registrados (usado por el hilo Watchdog de fondo)."""
        try:
            equipos = self.equipo_repo.find_many()
        except Exception as exc:
            app_logger.debug("Watchdog omitido temporalmente: %s", exc.__class__.__name__)
            return
        for equipo in equipos:
            try:
                self.evaluate_equipment(equipo, dispatch_async=dispatch_async)
            except Exception as exc:
                app_logger.error(
                    "Error en watchdog de conectividad para %s: %s",
                    equipo.get("codigo_equipo"),
                    exc.__class__.__name__,
                )


def _watchdog_loop() -> None:
    # Espera breve inicial tras el arranque de Gunicorn/Django
    time.sleep(10)
    while True:
        try:
            if settings.SENSICE.get("MONGODB_URI"):
                ConnectivityWatchdogService().check_all_equipment(dispatch_async=False)
        except Exception as exc:
            app_logger.debug("Iteración watchdog omitida: %s", exc.__class__.__name__)
        time.sleep(WATCHDOG_POLL_INTERVAL_SECONDS)


def start_connectivity_watchdog_daemon() -> bool:
    """Inicia una única vez el hilo daemon Watchdog en procesos de servidor web reales."""
    global _watchdog_started
    blocked_cmds = {"test", "check", "collectstatic", "seed_sensice", "makemigrations", "migrate", "shell"}
    if any(cmd in sys.argv for cmd in blocked_cmds):
        return False

    with _watchdog_lock:
        if _watchdog_started:
            return False
        _watchdog_started = True
        worker = threading.Thread(
            target=_watchdog_loop,
            name="sensice-connectivity-watchdog",
            daemon=True,
        )
        worker.start()
        return True


def serialize_reading(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(doc["_id"]),
        "timestamp": to_utc_iso(doc.get("timestamp")),
        "temperatura": round(float(doc.get("temperatura", 0.0)), 2),
        "estado_energia": doc.get("estado_energia", "NORMAL"),
        "evento": doc.get("evento", "NORMAL"),
    }


class MonitorDashboardService:
    """Entrega la vista en tiempo real del Dashboard y ventanas temporales."""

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
        equipo = self.equipo_repo.get_required_by_code(codigo_equipo)

        equipo_id = equipo["_id"]
        now_utc = datetime.now(timezone.utc)

        if selected_window == "24h":
            raw_series = self.lectura_repo.find_by_date_range(
                equipo_id, start_utc=now_utc - timedelta(hours=24), limit=600
            )
        elif selected_window == "7d":
            raw_series = self.lectura_repo.find_by_date_range(
                equipo_id, start_utc=now_utc - timedelta(days=7), limit=600
            )
        else:
            raw_series = self.lectura_repo.get_latest(equipo_id, limit=36)

        latest_docs = self.lectura_repo.get_latest(equipo_id, limit=1)
        latest_raw = latest_docs[0] if latest_docs else None
        ultima_lectura = serialize_reading(latest_raw) if latest_raw else None

        conectividad = ConnectivityWatchdogService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
        ).evaluate_equipment(
            equipo,
            latest_reading=latest_raw,
            now_utc=now_utc,
            dispatch_async=True,
        )

        # Orden cronológico ascendente para Chart.js (izquierda -> derecha)
        ordered_series = [serialize_reading(doc) for doc in reversed(raw_series)]

        temps = [item["temperatura"] for item in ordered_series]
        stats = {
            "count": len(temps),
            "min_temp": round(min(temps), 1) if temps else None,
            "max_temp": round(max(temps), 1) if temps else None,
            "avg_temp": round(sum(temps) / len(temps), 1) if temps else None,
        }

        incidentes_activos = consolidate_active_incidents(
            self.incidente_repo.get_active_incidents(equipo_id),
            temp_min=float(equipo.get("temp_min", 2.0)),
            temp_max=float(equipo.get("temp_max", 8.0)),
        )
        insumos_activos_count = self.insumo_repo.count(
            {"equipo_id": equipo_id, "activo": True}
        )

        return {
            "window": selected_window,
            "server_time": to_utc_iso(now_utc),
            "equipo": serialize_equipment(equipo),
            "conectividad": conectividad,
            "ultima_lectura": ultima_lectura,
            "series": ordered_series,
            "stats": stats,
            "incidentes_activos": incidentes_activos,
            "insumos_activos_count": insumos_activos_count,
        }


class ThresholdService:
    """Configuración y auditoría de umbrales térmicos exclusiva del rol ADMIN."""

    def __init__(
        self,
        *,
        equipo_repo: EquipoRepository | None = None,
        lectura_repo: LecturaRepository | None = None,
    ) -> None:
        self.equipo_repo = equipo_repo or EquipoRepository()
        self.lectura_repo = lectura_repo or LecturaRepository()

    def get_thresholds(self, codigo_equipo: str | None = None) -> dict[str, Any]:
        equipo = self.equipo_repo.get_required_by_code(codigo_equipo)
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
        equipo = self.equipo_repo.get_required_by_code(codigo_equipo)
        code = equipo["codigo_equipo"]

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
