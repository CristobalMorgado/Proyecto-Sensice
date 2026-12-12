"""
Repositorios de equipos de refrigeración, lecturas térmicas (append-only)
e incidentes/alertas críticas en MongoDB Atlas.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from django.conf import settings
from pymongo import DESCENDING

from core.db.base_repository import AppendOnlyRepository, BaseRepository
from core.exceptions import ImmutabilityViolationError, ResourceNotFoundError


class EquipoRepository(BaseRepository):
    """Gestiona equipos monitoreados (colección: equipos_refrigeracion)."""

    collection_name = "equipos_refrigeracion"

    def find_by_code(self, codigo_equipo: str) -> dict[str, Any] | None:
        return self.find_one({"codigo_equipo": (codigo_equipo or "").strip()})

    def get_required_by_code(self, codigo_equipo: str | None = None) -> dict[str, Any]:
        """Obtiene el equipo solicitado (o el equipo por defecto) garantizando su existencia."""
        code = (codigo_equipo or settings.SENSICE["DEFAULT_EQUIPMENT_CODE"]).strip()
        equipo = self.find_by_code(code)
        if not equipo:
            raise ResourceNotFoundError(
                f"El equipo '{code}' no está inicializado. Ejecuta seed_sensice."
            )
        return equipo

    def find_by_api_key_hash(self, api_key_hash: str) -> dict[str, Any] | None:
        return self.find_one({"api_key_hash": (api_key_hash or "").strip()})

    def create_equipment(
        self,
        *,
        codigo_equipo: str,
        nombre: str,
        ubicacion: str,
        api_key_hash: str,
        temp_min: float = 2.0,
        temp_max: float = 8.0,
        umbral_actualizado_por: ObjectId | None = None,
        umbral_actualizado_por_nombre: str = "Configuración Inicial",
    ) -> ObjectId:
        now = datetime.now(timezone.utc)
        document = {
            "codigo_equipo": codigo_equipo.strip(),
            "nombre": nombre.strip(),
            "ubicacion": ubicacion.strip(),
            "api_key_hash": api_key_hash,
            "estado_actual": "OPTIMO",
            "temp_min": float(temp_min),
            "temp_max": float(temp_max),
            "umbral_actualizado_por": umbral_actualizado_por,
            "umbral_actualizado_por_nombre": umbral_actualizado_por_nombre,
            "umbral_actualizado_en": now,
            "creado_en": now,
        }
        return self.insert_one(document)

    def update_state(self, equipo_id: str | ObjectId, estado_actual: str) -> bool:
        return self.update_by_id(equipo_id, {"estado_actual": estado_actual})

    def update_alert_state(self, equipo_id: str | ObjectId, estado_alertas: dict[str, Any]) -> bool:
        """Persiste el estado anti-spam de alertas activas (último correo térmico ±6 °C y corte 220V)."""
        return self.update_by_id(equipo_id, {"estado_alertas": dict(estado_alertas)})

    def record_heartbeat(
        self,
        equipo_id: str | ObjectId,
        *,
        timestamp: datetime,
        temperatura: float,
    ) -> bool:
        """Registra pulso vivo del nodo IoT sin sobreescribir timeout ni modo mantenimiento."""
        oid = self.parse_object_id(equipo_id)
        result = self.collection.update_one(
            {"_id": oid},
            {
                "$set": {
                    "conectividad.online": True,
                    "conectividad.ultima_comunicacion_en": timestamp,
                    "conectividad.ultima_temperatura": round(float(temperatura), 2),
                    "conectividad.sin_senal_desde": None,
                    "conectividad.sin_senal_notificado": False,
                    "conectividad.sin_senal_confirmado": False,
                    "conectividad.sin_senal_confirmado_por": None,
                }
            },
        )
        return result.matched_count > 0

    def claim_offline_transition(
        self,
        equipo_id: str | ObjectId,
        *,
        sin_senal_desde: datetime,
        notify_email: bool,
    ) -> bool:
        """
        Reclama atómicamente la transición a SIN_SENAL para evitar correos duplicados
        cuando Gunicorn corre múltiples workers o el dashboard refresca en paralelo.
        """
        oid = self.parse_object_id(equipo_id)
        if notify_email:
            result = self.collection.update_one(
                {"_id": oid, "conectividad.sin_senal_notificado": {"$ne": True}},
                {
                    "$set": {
                        "conectividad.online": False,
                        "conectividad.sin_senal_desde": sin_senal_desde,
                        "conectividad.sin_senal_notificado": True,
                        "conectividad.sin_senal_confirmado": False,
                        "conectividad.sin_senal_confirmado_por": None,
                    }
                },
            )
            return result.modified_count == 1

        # En modo mantenimiento marca offline visualmente sin disparar correo
        result = self.collection.update_one(
            {"_id": oid, "conectividad.online": {"$ne": False}},
            {
                "$set": {
                    "conectividad.online": False,
                    "conectividad.sin_senal_desde": sin_senal_desde,
                }
            },
        )
        return result.modified_count == 1

    def acknowledge_offline(
        self, equipo_id: str | ObjectId, *, usuario_nombre: str
    ) -> bool:
        """Permite al operador confirmar el aviso visual de pérdida de señal."""
        oid = self.parse_object_id(equipo_id)
        result = self.collection.update_one(
            {"_id": oid},
            {
                "$set": {
                    "conectividad.sin_senal_confirmado": True,
                    "conectividad.sin_senal_confirmado_por": usuario_nombre.strip(),
                }
            },
        )
        return result.matched_count > 0

    def update_connectivity_settings(
        self,
        equipo_id: str | ObjectId,
        *,
        timeout_segundos: int | None = None,
        intervalo_envio_segundos: int | None = None,
        modo_mantenimiento: bool | None = None,
        admin_name: str,
    ) -> bool:
        """Actualiza timeout del watchdog, frecuencia de envío IoT y/o modo mantenimiento (exclusivo ADMIN)."""
        oid = self.parse_object_id(equipo_id)
        set_fields: dict[str, Any] = {
            "conectividad.mantenimiento_actualizado_por": admin_name.strip(),
            "conectividad.mantenimiento_actualizado_en": datetime.now(timezone.utc),
        }
        if timeout_segundos is not None:
            set_fields["conectividad.timeout_segundos"] = int(timeout_segundos)
        if intervalo_envio_segundos is not None:
            set_fields["conectividad.intervalo_envio_segundos"] = int(intervalo_envio_segundos)
        if modo_mantenimiento is not None:
            set_fields["conectividad.modo_mantenimiento"] = bool(modo_mantenimiento)
            if not modo_mantenimiento:
                # Al salir de mantenimiento, habilita nuevamente detección limpia de desconexión
                set_fields["conectividad.sin_senal_notificado"] = False
                set_fields["conectividad.sin_senal_confirmado"] = False

        result = self.collection.update_one({"_id": oid}, {"$set": set_fields})
        return result.matched_count > 0

    def update_thresholds(
        self,
        equipo_id: str | ObjectId,
        *,
        temp_min: float,
        temp_max: float,
        admin_id: ObjectId,
        admin_name: str,
    ) -> bool:
        return self.update_by_id(
            equipo_id,
            {
                "temp_min": float(temp_min),
                "temp_max": float(temp_max),
                "umbral_actualizado_por": admin_id,
                "umbral_actualizado_por_nombre": admin_name.strip(),
                "umbral_actualizado_en": datetime.now(timezone.utc),
            },
        )

    def rotate_api_key_hash(self, equipo_id: str | ObjectId, new_api_key_hash: str) -> bool:
        return self.update_by_id(equipo_id, {"api_key_hash": new_api_key_hash})


class LecturaRepository(AppendOnlyRepository):
    """
    Bitácora histórica de telemetría estrictamente de solo inserción (colección: lecturas_termicas).
    Hereda de AppendOnlyRepository impidiendo edición o borrado para preservar integridad histórica.
    """

    collection_name = "lecturas_termicas"

    def record_reading(
        self,
        *,
        equipo_id: ObjectId,
        temperatura: float,
        estado_energia: str,
        evento: str,
        timestamp: datetime | None = None,
    ) -> ObjectId:
        document = {
            "equipo_id": equipo_id,
            "timestamp": timestamp or datetime.now(timezone.utc),
            "temperatura": round(float(temperatura), 2),
            "estado_energia": estado_energia,
            "evento": evento,
        }
        return self.insert_one(document)

    def get_latest(self, equipo_id: ObjectId, limit: int = 20) -> list[dict[str, Any]]:
        return self.find_many(
            query={"equipo_id": equipo_id},
            sort=[("timestamp", DESCENDING)],
            limit=limit,
        )

    def find_by_date_range(
        self,
        equipo_id: ObjectId,
        *,
        start_utc: datetime | None = None,
        end_utc: datetime | None = None,
        limit: int = 2000,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"equipo_id": equipo_id}
        if start_utc or end_utc:
            ts_filter: dict[str, Any] = {}
            if start_utc:
                ts_filter["$gte"] = start_utc
            if end_utc:
                ts_filter["$lte"] = end_utc
            query["timestamp"] = ts_filter
        return self.find_many(query=query, sort=[("timestamp", DESCENDING)], limit=limit)


class IncidenteRepository(BaseRepository):
    """
    Registro auditable de incidentes críticos (colección: incidentes_alertas).
    Bloquea borrado y edición de los datos originales del evento; únicamente permite
    registrar el resultado SMTP y confirmar atención operativa (ACTIVO -> ATENDIDO).
    """

    collection_name = "incidentes_alertas"

    def update_by_id(self, record_id: str | ObjectId, fields: dict[str, Any]) -> bool:
        raise ImmutabilityViolationError(
            "Los incidentes críticos no pueden editarse libremente; usa marcar_atendido()."
        )

    def delete_by_id(self, record_id: str | ObjectId) -> bool:
        raise ImmutabilityViolationError(
            "Operación prohibida: los incidentes críticos de auditoría no pueden eliminarse."
        )

    def create_incident(
        self,
        *,
        equipo_id: ObjectId,
        lectura_id: ObjectId,
        usuarios_notificados: list[ObjectId],
        tipo_alerta: str,
        temperatura_registrada: float,
        notificado_smtp: bool = False,
        intentos_smtp: int = 0,
        timestamp: datetime | None = None,
        direccion_termica: str | None = None,
    ) -> ObjectId:
        ts = timestamp or datetime.now(timezone.utc)
        temp_val = round(float(temperatura_registrada), 2)
        document = {
            "equipo_id": equipo_id,
            "lectura_id": lectura_id,
            "usuarios_notificados": list(usuarios_notificados),
            "timestamp": ts,
            "tipo_alerta": tipo_alerta,
            "temperatura_registrada": temp_val,
            "ultima_temperatura": temp_val,
            "temp_extrema": temp_val,
            "lecturas_en_episodio": 1,
            "ultima_actualizacion_en": ts,
            "direccion_termica": direccion_termica,
            "notificado_smtp": bool(notificado_smtp),
            "intentos_smtp": int(intentos_smtp),
            "estado": "ACTIVO",
            "atendido_por": None,
            "atendido_por_nombre": None,
            "fecha_atencion": None,
            "nota_atencion": "",
        }
        return self.insert_one(document)

    def get_active_incidents(self, equipo_id: ObjectId) -> list[dict[str, Any]]:
        return self.find_many(
            query={"equipo_id": equipo_id, "estado": "ACTIVO"},
            sort=[("timestamp", DESCENDING)],
        )

    def get_active_by_type(
        self, equipo_id: ObjectId, tipo_alerta: str
    ) -> dict[str, Any] | None:
        """Retorna el incidente ACTIVO más reciente de un tipo específico para evitar duplicados."""
        items = self.find_many(
            query={"equipo_id": equipo_id, "estado": "ACTIVO", "tipo_alerta": tipo_alerta},
            sort=[("timestamp", DESCENDING)],
            limit=1,
        )
        return items[0] if items else None

    def actualizar_episodio_activo(
        self,
        incidente_id: str | ObjectId,
        *,
        temperatura: float,
        temp_min: float,
        temp_max: float,
        timestamp: datetime | None = None,
        direccion_termica: str | None = None,
    ) -> bool:
        """
        Actualiza únicamente las métricas en curso de un episodio ACTIVO existente
        (última lectura, pico extremo y contador) sin modificar timestamp ni valor inicial.
        """
        oid = self.parse_object_id(incidente_id)
        existing = self.find_by_id(oid)
        if not existing or existing.get("estado") != "ACTIVO":
            return False

        temp_val = round(float(temperatura), 2)
        prev_extrema = float(
            existing.get("temp_extrema", existing.get("temperatura_registrada", temp_val))
        )
        midpoint = (float(temp_min) + float(temp_max)) / 2.0
        new_extrema = (
            temp_val
            if abs(temp_val - midpoint) >= abs(prev_extrema - midpoint)
            else prev_extrema
        )

        set_fields: dict[str, Any] = {
            "ultima_temperatura": temp_val,
            "temp_extrema": round(new_extrema, 2),
            "ultima_actualizacion_en": timestamp or datetime.now(timezone.utc),
        }
        if direccion_termica is not None:
            set_fields["direccion_termica"] = direccion_termica

        result = self.collection.update_one(
            {"_id": oid, "estado": "ACTIVO"},
            {
                "$set": set_fields,
                "$inc": {"lecturas_en_episodio": 1},
            },
        )
        return result.matched_count > 0

    def find_by_date_range(
        self,
        equipo_id: ObjectId,
        *,
        start_utc: datetime | None = None,
        end_utc: datetime | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        query: dict[str, Any] = {"equipo_id": equipo_id}
        if start_utc or end_utc:
            ts_filter: dict[str, Any] = {}
            if start_utc:
                ts_filter["$gte"] = start_utc
            if end_utc:
                ts_filter["$lte"] = end_utc
            query["timestamp"] = ts_filter
        return self.find_many(query=query, sort=[("timestamp", DESCENDING)], limit=limit)

    def registrar_resultado_smtp(
        self,
        incidente_id: str | ObjectId,
        *,
        notificado_smtp: bool,
        intentos_smtp: int,
    ) -> bool:
        oid = self.parse_object_id(incidente_id)
        result = self.collection.update_one(
            {"_id": oid},
            {
                "$set": {
                    "notificado_smtp": bool(notificado_smtp),
                    "intentos_smtp": int(intentos_smtp),
                }
            },
        )
        return result.matched_count > 0

    def marcar_atendido(
        self,
        incidente_id: str | ObjectId,
        *,
        usuario_id: ObjectId,
        usuario_nombre: str,
        nota_atencion: str = "",
    ) -> bool:
        """Transición controlada ACTIVO -> ATENDIDO preservando íntegro el evento original."""
        oid = self.parse_object_id(incidente_id)
        result = self.collection.update_one(
            {"_id": oid, "estado": "ACTIVO"},
            {
                "$set": {
                    "estado": "ATENDIDO",
                    "atendido_por": usuario_id,
                    "atendido_por_nombre": usuario_nombre.strip(),
                    "fecha_atencion": datetime.now(timezone.utc),
                    "nota_atencion": (nota_atencion or "").strip()[:300],
                }
            },
        )
        return result.matched_count > 0

    def marcar_atendidos_por_tipo(
        self,
        equipo_id: ObjectId,
        tipo_alerta: str,
        *,
        usuario_id: ObjectId,
        usuario_nombre: str,
        nota_atencion: str = "",
    ) -> int:
        """
        Atiende en bloque todos los incidentes ACTIVOS del mismo tipo para un equipo,
        garantizando confirmación visual global en 1 solo clic (incluidos duplicados previos).
        """
        result = self.collection.update_many(
            {"equipo_id": equipo_id, "tipo_alerta": tipo_alerta, "estado": "ACTIVO"},
            {
                "$set": {
                    "estado": "ATENDIDO",
                    "atendido_por": usuario_id,
                    "atendido_por_nombre": usuario_nombre.strip(),
                    "fecha_atencion": datetime.now(timezone.utc),
                    "nota_atencion": (nota_atencion or "").strip()[:300],
                }
            },
        )
        return int(result.matched_count)
