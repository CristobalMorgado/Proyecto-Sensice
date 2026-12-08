"""
Esquemas JSON ($jsonSchema) e índices oficiales de la base de datos sensice_db
en MongoDB Atlas (5 colecciones definidas en EVA 2 y Guía ABPro Unidad 3 — 3.1.2).
"""

from __future__ import annotations

import logging
from typing import Any

from pymongo import ASCENDING, DESCENDING, IndexModel
from pymongo.database import Database
from pymongo.errors import CollectionInvalid, OperationFailure

logger = logging.getLogger("sensice.app")

OFFICIAL_COLLECTIONS: tuple[str, ...] = (
    "usuarios",
    "equipos_refrigeracion",
    "insumos",
    "lecturas_termicas",
    "incidentes_alertas",
)

COLLECTION_SCHEMAS: dict[str, dict[str, Any]] = {
    "usuarios": {
        "$jsonSchema": {
            "bsonType": "object",
            "required": ["nombre", "email", "password_hash", "rol", "activo"],
            "properties": {
                "nombre": {"bsonType": "string", "minLength": 2, "maxLength": 120},
                "email": {"bsonType": "string", "minLength": 5, "maxLength": 254},
                "password_hash": {"bsonType": "string", "minLength": 20},
                "rol": {"enum": ["ADMIN", "OPERADOR"]},
                "activo": {"bsonType": "bool"},
                "session_version": {"bsonType": "int", "minimum": 1},
            },
        }
    },
    "equipos_refrigeracion": {
        "$jsonSchema": {
            "bsonType": "object",
            "required": [
                "codigo_equipo",
                "ubicacion",
                "api_key_hash",
                "estado_actual",
                "temp_min",
                "temp_max",
            ],
            "properties": {
                "codigo_equipo": {"bsonType": "string", "minLength": 3, "maxLength": 64},
                "nombre": {"bsonType": "string", "maxLength": 120},
                "ubicacion": {"bsonType": "string", "maxLength": 160},
                "api_key_hash": {"bsonType": "string", "minLength": 64, "maxLength": 64},
                "estado_actual": {"enum": ["OPTIMO", "PREVENTIVO", "CRITICO"]},
                "temp_min": {"bsonType": ["double", "int"]},
                "temp_max": {"bsonType": ["double", "int"]},
            },
        }
    },
    "insumos": {
        "$jsonSchema": {
            "bsonType": "object",
            "required": [
                "equipo_id",
                "usuario_id",
                "nombre",
                "temp_min",
                "temp_max",
                "stock",
                "precio_unitario",
                "fecha_vencimiento",
                "activo",
            ],
            "properties": {
                "equipo_id": {"bsonType": "objectId"},
                "usuario_id": {"bsonType": "objectId"},
                "nombre": {"bsonType": "string", "minLength": 2, "maxLength": 150},
                "lote": {"bsonType": "string", "maxLength": 80},
                "temp_min": {"bsonType": ["double", "int"]},
                "temp_max": {"bsonType": ["double", "int"]},
                "stock": {"bsonType": "int", "minimum": 0},
                "precio_unitario": {"bsonType": "int", "minimum": 0},
                "fecha_vencimiento": {"bsonType": "date"},
                "activo": {"bsonType": "bool"},
            },
        }
    },
    "lecturas_termicas": {
        "$jsonSchema": {
            "bsonType": "object",
            "required": ["equipo_id", "timestamp", "temperatura", "estado_energia", "evento"],
            "properties": {
                "equipo_id": {"bsonType": "objectId"},
                "timestamp": {"bsonType": "date"},
                "temperatura": {"bsonType": ["double", "int"]},
                "estado_energia": {"enum": ["NORMAL", "CORTE_220V"]},
                "evento": {"enum": ["NORMAL", "PREVENTIVO", "CRITICO"]},
            },
        }
    },
    "incidentes_alertas": {
        "$jsonSchema": {
            "bsonType": "object",
            "required": [
                "equipo_id",
                "lectura_id",
                "usuarios_notificados",
                "timestamp",
                "tipo_alerta",
                "notificado_smtp",
                "estado",
            ],
            "properties": {
                "equipo_id": {"bsonType": "objectId"},
                "lectura_id": {"bsonType": "objectId"},
                "usuarios_notificados": {
                    "bsonType": "array",
                    "items": {"bsonType": "objectId"},
                },
                "timestamp": {"bsonType": "date"},
                "tipo_alerta": {"enum": ["CORTE_220V", "TEMP_CRITICA"]},
                "notificado_smtp": {"bsonType": "bool"},
                "estado": {"enum": ["ACTIVO", "ATENDIDO"]},
            },
        }
    },
}

COLLECTION_INDEXES: dict[str, list[IndexModel]] = {
    "usuarios": [
        IndexModel([("email", ASCENDING)], unique=True, name="idx_usuarios_email_unique"),
        IndexModel([("activo", ASCENDING), ("rol", ASCENDING)], name="idx_usuarios_activo_rol"),
    ],
    "equipos_refrigeracion": [
        IndexModel(
            [("codigo_equipo", ASCENDING)], unique=True, name="idx_equipos_codigo_unique"
        ),
        IndexModel(
            [("api_key_hash", ASCENDING)], unique=True, name="idx_equipos_api_key_unique"
        ),
    ],
    "insumos": [
        IndexModel(
            [("equipo_id", ASCENDING), ("activo", ASCENDING)], name="idx_insumos_equipo_activo"
        ),
        IndexModel([("fecha_vencimiento", ASCENDING)], name="idx_insumos_vencimiento"),
    ],
    "lecturas_termicas": [
        IndexModel(
            [("equipo_id", ASCENDING), ("timestamp", DESCENDING)],
            name="idx_lecturas_equipo_ts_desc",
        ),
        IndexModel([("timestamp", DESCENDING)], name="idx_lecturas_ts_desc"),
    ],
    "incidentes_alertas": [
        IndexModel(
            [("equipo_id", ASCENDING), ("timestamp", DESCENDING)],
            name="idx_incidentes_equipo_ts_desc",
        ),
        IndexModel(
            [("equipo_id", ASCENDING), ("estado", ASCENDING)], name="idx_incidentes_equipo_estado"
        ),
    ],
}


def ensure_schema_and_indexes(database: Database) -> dict[str, dict[str, Any]]:
    """
    Crea de forma idempotente las 5 colecciones oficiales, sus validadores $jsonSchema
    y sus índices de rendimiento (< 2s en dashboard y reportes).
    """
    existing = set(database.list_collection_names())
    report: dict[str, dict[str, Any]] = {}

    for name in OFFICIAL_COLLECTIONS:
        validator = COLLECTION_SCHEMAS[name]
        created = False
        validator_applied = False

        if name not in existing:
            try:
                database.create_collection(
                    name,
                    validator=validator,
                    validationLevel="moderate",
                    validationAction="error",
                )
                created = True
                validator_applied = True
            except CollectionInvalid:
                created = False
            except OperationFailure as exc:
                logger.warning("No se pudo aplicar validator al crear '%s': %s", name, exc)
                database.create_collection(name)
                created = True
        else:
            try:
                database.command(
                    "collMod",
                    name,
                    validator=validator,
                    validationLevel="moderate",
                    validationAction="error",
                )
                validator_applied = True
            except OperationFailure:
                # Algunos usuarios de Atlas con permisos mínimos no permiten collMod.
                logger.info("Omitiendo collMod en '%s' por permisos del usuario de BD.", name)

        created_indexes = database[name].create_indexes(COLLECTION_INDEXES[name])
        report[name] = {
            "created": created,
            "validator_applied": validator_applied,
            "indexes": created_indexes,
        }

    return report


def get_collections_summary(database: Database) -> list[dict[str, Any]]:
    """Retorna el estado y conteo de documentos de las 5 colecciones oficiales."""
    existing = set(database.list_collection_names())
    summary: list[dict[str, Any]] = []
    for name in OFFICIAL_COLLECTIONS:
        is_present = name in existing
        doc_count = database[name].count_documents({}) if is_present else 0
        index_count = len(list(database[name].list_indexes())) if is_present else 0
        summary.append(
            {
                "name": name,
                "exists": is_present,
                "documents": doc_count,
                "indexes": index_count,
                "append_only": name == "lecturas_termicas",
            }
        )
    return summary
