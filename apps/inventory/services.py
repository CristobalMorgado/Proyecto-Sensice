"""
Servicios de dominio del Mini-Inventario de Insumos Termosensibles (HU03 / RF05 / CU03 / BPMN-03).
Gestiona registro, edición, baja lógica, valorización en CLP y alertas de vencimiento/stock.
"""

from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from bson import ObjectId
from django.conf import settings

from apps.inventory.repositories import InsumoRepository
from apps.monitoring.repositories import EquipoRepository
from core.exceptions import DomainValidationError, ResourceNotFoundError
from core.security.validators import validate_temperature_range

security_logger = logging.getLogger("sensice.security")

CHILE_TZ = ZoneInfo("America/Santiago")
EXPIRY_WARNING_DAYS = 30
LOW_STOCK_THRESHOLD = 5


def _date_to_utc_datetime(value: date) -> datetime:
    """Almacena la fecha de vencimiento como ISODate UTC (mediodía UTC para evitar corrimientos de día)."""
    return datetime(value.year, value.month, value.day, 12, 0, 0, tzinfo=timezone.utc)


def _serialize_insumo(
    doc: dict[str, Any],
    *,
    equipo_temp_min: float,
    equipo_temp_max: float,
    today_chile: date,
) -> dict[str, Any]:
    raw_venc = doc.get("fecha_vencimiento")
    if isinstance(raw_venc, datetime):
        venc_date = raw_venc.date()
    elif isinstance(raw_venc, date):
        venc_date = raw_venc
    else:
        venc_date = today_chile

    days_to_expiry = (venc_date - today_chile).days
    if days_to_expiry < 0:
        estado_vencimiento = "VENCIDO"
    elif days_to_expiry <= EXPIRY_WARNING_DAYS:
        estado_vencimiento = "POR_VENCER"
    else:
        estado_vencimiento = "VIGENTE"

    stock = int(doc.get("stock", 0))
    precio = int(doc.get("precio_unitario", 0))
    temp_min = round(float(doc.get("temp_min", 2.0)), 2)
    temp_max = round(float(doc.get("temp_max", 8.0)), 2)

    # Verifica si el rango actual del refrigerador cubre el rango exigido por el fármaco
    compatible_equipo = equipo_temp_min >= temp_min and equipo_temp_max <= temp_max

    return {
        "id": str(doc["_id"]),
        "nombre": doc["nombre"],
        "lote": doc.get("lote", ""),
        "temp_min": temp_min,
        "temp_max": temp_max,
        "stock": stock,
        "precio_unitario": precio,
        "valor_total": stock * precio,
        "fecha_vencimiento": venc_date.isoformat(),
        "dias_para_vencer": days_to_expiry,
        "estado_vencimiento": estado_vencimiento,
        "stock_bajo": stock <= LOW_STOCK_THRESHOLD,
        "compatible_equipo": compatible_equipo,
        "activo": bool(doc.get("activo", True)),
    }


class InventoryService:
    """Orquesta operaciones CRUD con baja lógica sobre la colección insumos."""

    def __init__(
        self,
        *,
        insumo_repo: InsumoRepository | None = None,
        equipo_repo: EquipoRepository | None = None,
    ) -> None:
        self.insumo_repo = insumo_repo or InsumoRepository()
        self.equipo_repo = equipo_repo or EquipoRepository()

    def _get_default_equipment(self, codigo_equipo: str | None = None) -> dict[str, Any]:
        code = codigo_equipo or settings.SENSICE["DEFAULT_EQUIPMENT_CODE"]
        equipo = self.equipo_repo.find_by_code(code)
        if not equipo:
            raise ResourceNotFoundError(
                f"El equipo '{code}' no está inicializado. Ejecuta seed_sensice."
            )
        return equipo

    def list_inventory(
        self,
        *,
        include_inactive: bool = False,
        codigo_equipo: str | None = None,
    ) -> dict[str, Any]:
        equipo = self._get_default_equipment(codigo_equipo)
        equipo_id = equipo["_id"]
        eq_min = float(equipo.get("temp_min", 2.0))
        eq_max = float(equipo.get("temp_max", 8.0))
        today = datetime.now(CHILE_TZ).date()

        all_docs = self.insumo_repo.list_all_by_equipment(equipo_id)
        serialized_all = [
            _serialize_insumo(doc, equipo_temp_min=eq_min, equipo_temp_max=eq_max, today_chile=today)
            for doc in all_docs
        ]
        active_items = [item for item in serialized_all if item["activo"]]

        summary = {
            "total_activos": len(active_items),
            "total_registrados": len(serialized_all),
            "unidades_totales": sum(item["stock"] for item in active_items),
            "valor_total_clp": sum(item["valor_total"] for item in active_items),
            "alertas_vencimiento": sum(
                1 for item in active_items if item["estado_vencimiento"] in {"POR_VENCER", "VENCIDO"}
            ),
            "alertas_stock_bajo": sum(1 for item in active_items if item["stock_bajo"]),
        }

        return {
            "equipo": {
                "codigo_equipo": equipo["codigo_equipo"],
                "temp_min": eq_min,
                "temp_max": eq_max,
            },
            "resumen": summary,
            "insumos": serialized_all if include_inactive else active_items,
        }

    def create_insumo(
        self,
        *,
        nombre: str,
        lote: str,
        temp_min: float,
        temp_max: float,
        stock: int,
        precio_unitario: int,
        fecha_vencimiento: date,
        actor_user: dict[str, Any],
        codigo_equipo: str | None = None,
    ) -> dict[str, Any]:
        clean_min, clean_max = validate_temperature_range(temp_min, temp_max)
        if stock <= 0:
            raise DomainValidationError("El stock inicial debe ser mayor que cero.")
        if precio_unitario < 0:
            raise DomainValidationError("El precio unitario no puede ser negativo.")

        today = datetime.now(CHILE_TZ).date()
        if fecha_vencimiento < today:
            raise DomainValidationError("No se puede registrar un insumo con fecha expirada.")

        equipo = self._get_default_equipment(codigo_equipo)
        new_id = self.insumo_repo.create_insumo(
            equipo_id=equipo["_id"],
            usuario_id=ObjectId(actor_user["id"]),
            nombre=nombre,
            lote=lote,
            temp_min=clean_min,
            temp_max=clean_max,
            stock=stock,
            precio_unitario=precio_unitario,
            fecha_vencimiento=_date_to_utc_datetime(fecha_vencimiento),
        )
        created = self.insumo_repo.find_by_id(new_id)
        security_logger.info(
            "Usuario %s (%s) registró insumo '%s' (stock=%d).",
            actor_user["email"],
            actor_user["rol"],
            created["nombre"],
            stock,
        )
        return _serialize_insumo(
            created,
            equipo_temp_min=float(equipo.get("temp_min", 2.0)),
            equipo_temp_max=float(equipo.get("temp_max", 8.0)),
            today_chile=today,
        )

    def update_insumo(
        self,
        insumo_id: str,
        *,
        nombre: str,
        lote: str,
        temp_min: float,
        temp_max: float,
        stock: int,
        precio_unitario: int,
        fecha_vencimiento: date,
        actor_user: dict[str, Any],
        codigo_equipo: str | None = None,
    ) -> dict[str, Any]:
        clean_min, clean_max = validate_temperature_range(temp_min, temp_max)
        if stock < 0 or precio_unitario < 0:
            raise DomainValidationError("Stock y precio unitario no pueden ser negativos.")

        target = self.insumo_repo.find_by_id(insumo_id)
        if not target:
            raise ResourceNotFoundError("El insumo indicado no existe.")
        if not target.get("activo", True):
            raise DomainValidationError("No se puede editar un insumo que ya fue dado de baja.")

        equipo = self._get_default_equipment(codigo_equipo)
        self.insumo_repo.update_insumo(
            target["_id"],
            nombre=nombre,
            lote=lote,
            temp_min=clean_min,
            temp_max=clean_max,
            stock=stock,
            precio_unitario=precio_unitario,
            fecha_vencimiento=_date_to_utc_datetime(fecha_vencimiento),
        )
        updated = self.insumo_repo.find_by_id(target["_id"])
        security_logger.info(
            "Usuario %s (%s) actualizó insumo '%s' (stock=%d).",
            actor_user["email"],
            actor_user["rol"],
            updated["nombre"],
            stock,
        )
        return _serialize_insumo(
            updated,
            equipo_temp_min=float(equipo.get("temp_min", 2.0)),
            equipo_temp_max=float(equipo.get("temp_max", 8.0)),
            today_chile=datetime.now(CHILE_TZ).date(),
        )

    def dar_de_baja_insumo(
        self,
        insumo_id: str,
        *,
        actor_user: dict[str, Any],
        codigo_equipo: str | None = None,
    ) -> dict[str, Any]:
        target = self.insumo_repo.find_by_id(insumo_id)
        if not target:
            raise ResourceNotFoundError("El insumo indicado no existe.")
        if not target.get("activo", True):
            raise DomainValidationError("Este insumo ya fue dado de baja anteriormente.")

        equipo = self._get_default_equipment(codigo_equipo)
        self.insumo_repo.dar_de_baja(target["_id"])
        updated = self.insumo_repo.find_by_id(target["_id"])
        security_logger.info(
            "Usuario %s (%s) dio de baja lógica el insumo '%s'.",
            actor_user["email"],
            actor_user["rol"],
            updated["nombre"],
        )
        return _serialize_insumo(
            updated,
            equipo_temp_min=float(equipo.get("temp_min", 2.0)),
            equipo_temp_max=float(equipo.get("temp_max", 8.0)),
            today_chile=datetime.now(CHILE_TZ).date(),
        )
