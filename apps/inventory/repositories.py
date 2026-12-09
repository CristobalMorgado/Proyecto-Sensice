"""Repositorio de insumos termosensibles con baja lógica (colección: insumos)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING

from core.db.base_repository import BaseRepository


class InsumoRepository(BaseRepository):
    """Gestiona vacunas y fármacos refrigerados preservando trazabilidad mediante baja lógica."""

    collection_name = "insumos"

    def list_active_by_equipment(self, equipo_id: ObjectId) -> list[dict[str, Any]]:
        return self.find_many(
            query={"equipo_id": equipo_id, "activo": True},
            sort=[("fecha_vencimiento", ASCENDING), ("nombre", ASCENDING)],
        )

    def list_all_by_equipment(self, equipo_id: ObjectId) -> list[dict[str, Any]]:
        return self.find_many(
            query={"equipo_id": equipo_id},
            sort=[("activo", -1), ("fecha_vencimiento", ASCENDING), ("nombre", ASCENDING)],
        )

    def create_insumo(
        self,
        *,
        equipo_id: ObjectId,
        usuario_id: ObjectId,
        nombre: str,
        temp_min: float,
        temp_max: float,
        stock: int,
        precio_unitario: int,
        fecha_vencimiento: datetime,
        lote: str = "",
    ) -> ObjectId:
        now = datetime.now(timezone.utc)
        document = {
            "equipo_id": equipo_id,
            "usuario_id": usuario_id,
            "nombre": nombre.strip(),
            "lote": (lote or "").strip(),
            "temp_min": round(float(temp_min), 2),
            "temp_max": round(float(temp_max), 2),
            "stock": int(stock),
            "precio_unitario": int(precio_unitario),
            "fecha_vencimiento": fecha_vencimiento,
            "activo": True,
            "creado_en": now,
            "actualizado_en": now,
        }
        return self.insert_one(document)

    def update_insumo(
        self,
        insumo_id: str | ObjectId,
        *,
        nombre: str,
        temp_min: float,
        temp_max: float,
        stock: int,
        precio_unitario: int,
        fecha_vencimiento: datetime,
        lote: str = "",
    ) -> bool:
        return self.update_by_id(
            insumo_id,
            {
                "nombre": nombre.strip(),
                "lote": (lote or "").strip(),
                "temp_min": round(float(temp_min), 2),
                "temp_max": round(float(temp_max), 2),
                "stock": int(stock),
                "precio_unitario": int(precio_unitario),
                "fecha_vencimiento": fecha_vencimiento,
                "actualizado_en": datetime.now(timezone.utc),
            },
        )

    def dar_de_baja(self, insumo_id: str | ObjectId) -> bool:
        """Baja lógica del insumo sin destruir el registro histórico (HU03 / CU03)."""
        return self.update_by_id(
            insumo_id,
            {"activo": False, "actualizado_en": datetime.now(timezone.utc)},
        )
