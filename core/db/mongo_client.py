"""
Administrador Singleton de conexión a MongoDB Atlas sobre TLS (PyMongo).
Nunca expone credenciales ni la URI en respuestas o logs.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import timezone
from typing import Any

import certifi
from django.conf import settings
from pymongo import MongoClient
from pymongo.database import Database
from pymongo.errors import PyMongoError

from core.exceptions import DatabaseUnavailableError

logger = logging.getLogger("sensice.app")


class MongoConnectionManager:
    """Gestiona una única instancia compartida y segura de MongoClient."""

    _lock = threading.Lock()
    _client: MongoClient | None = None
    _uri_cache: str | None = None

    @classmethod
    def get_client(cls) -> MongoClient:
        uri = settings.SENSICE.get("MONGODB_URI", "").strip()
        if not uri:
            raise DatabaseUnavailableError(
                "MONGODB_URI no está configurada en el archivo .env."
            )

        with cls._lock:
            if cls._client is None or cls._uri_cache != uri:
                if cls._client is not None:
                    cls._client.close()
                client_kwargs: dict[str, Any] = {
                    "serverSelectionTimeoutMS": 5000,
                    "connectTimeoutMS": 5000,
                    "socketTimeoutMS": 10000,
                    "retryWrites": True,
                    "tz_aware": True,
                    "tzinfo": timezone.utc,
                }
                if uri.startswith("mongodb+srv://") or "tls=true" in uri.lower():
                    client_kwargs["tls"] = True
                    client_kwargs["tlsCAFile"] = certifi.where()

                cls._client = MongoClient(uri, **client_kwargs)
                cls._uri_cache = uri

        return cls._client

    @classmethod
    def get_database(cls) -> Database:
        db_name = settings.SENSICE.get("MONGODB_DB_NAME", "sensice_db")
        return cls.get_client()[db_name]

    @classmethod
    def close(cls) -> None:
        with cls._lock:
            if cls._client is not None:
                cls._client.close()
                cls._client = None
                cls._uri_cache = None

    @classmethod
    def health_check(cls) -> dict[str, Any]:
        """Verifica la conectividad real contra MongoDB Atlas sin exponer secretos."""
        db_name = settings.SENSICE.get("MONGODB_DB_NAME", "sensice_db")
        uri = settings.SENSICE.get("MONGODB_URI", "").strip()

        if not uri:
            return {
                "configured": False,
                "connected": False,
                "database": db_name,
                "latency_ms": None,
                "collections": [],
                "message": "Pendiente de configurar MONGODB_URI en .env (Paso 2).",
            }

        started = time.perf_counter()
        try:
            db = cls.get_database()
            db.command("ping")
            latency_ms = round((time.perf_counter() - started) * 1000, 1)
            collections = sorted(db.list_collection_names())
            return {
                "configured": True,
                "connected": True,
                "database": db_name,
                "latency_ms": latency_ms,
                "collections": collections,
                "message": "Conectado a MongoDB Atlas sobre TLS.",
            }
        except PyMongoError as exc:
            logger.error("Error de conexión a MongoDB Atlas: %s", exc.__class__.__name__)
            return {
                "configured": True,
                "connected": False,
                "database": db_name,
                "latency_ms": None,
                "collections": [],
                "message": "No fue posible conectar con MongoDB Atlas. Verifica URI, IP autorizada y credenciales.",
            }
