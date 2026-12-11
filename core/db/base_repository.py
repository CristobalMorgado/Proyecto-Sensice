"""
Patrón Repositorio reutilizable y heredable para las colecciones de sensice_db.
Incluye protección anti NoSQL Injection y clase hija AppendOnlyRepository para bitácoras inalterables.
"""

from __future__ import annotations

from abc import ABC
from typing import Any

from bson import ObjectId
from bson.errors import InvalidId
from pymongo.collection import Collection
from pymongo.errors import PyMongoError

from core.db.mongo_client import MongoConnectionManager
from core.exceptions import (
    DatabaseUnavailableError,
    DomainValidationError,
    ImmutabilityViolationError,
)
from core.security.validators import assert_safe_mongo_payload


class BaseRepository(ABC):
    """Repositorio base genérico con consultas parametrizadas y validación de entrada."""

    collection_name: str = ""

    def __init__(self, database=None) -> None:
        self._database = database
        if not self.collection_name:
            raise ValueError(f"{self.__class__.__name__} debe definir 'collection_name'.")

    @property
    def collection(self) -> Collection:
        db = self._database if self._database is not None else MongoConnectionManager.get_database()
        return db[self.collection_name]

    @staticmethod
    def parse_object_id(value: str | ObjectId) -> ObjectId:
        if isinstance(value, ObjectId):
            return value
        if not isinstance(value, str):
            raise DomainValidationError("Identificador de registro inválido.")
        try:
            return ObjectId(value.strip())
        except (InvalidId, TypeError) as exc:
            raise DomainValidationError("Identificador de registro con formato inválido.") from exc

    def find_by_id(self, record_id: str | ObjectId) -> dict[str, Any] | None:
        oid = self.parse_object_id(record_id)
        try:
            return self.collection.find_one({"_id": oid})
        except PyMongoError as exc:
            raise DatabaseUnavailableError() from exc

    def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        try:
            return self.collection.find_one(query)
        except PyMongoError as exc:
            raise DatabaseUnavailableError() from exc

    def find_many(
        self,
        query: dict[str, Any] | None = None,
        sort: list[tuple[str, int]] | None = None,
        limit: int = 0,
    ) -> list[dict[str, Any]]:
        try:
            cursor = self.collection.find(query or {})
            if sort:
                cursor = cursor.sort(sort)
            if limit > 0:
                cursor = cursor.limit(limit)
            return list(cursor)
        except PyMongoError as exc:
            raise DatabaseUnavailableError() from exc

    def insert_one(self, document: dict[str, Any]) -> ObjectId:
        assert_safe_mongo_payload(document)
        try:
            result = self.collection.insert_one(document)
            return result.inserted_id
        except PyMongoError as exc:
            raise DatabaseUnavailableError() from exc

    def update_by_id(self, record_id: str | ObjectId, fields: dict[str, Any]) -> bool:
        assert_safe_mongo_payload(fields)
        oid = self.parse_object_id(record_id)
        try:
            result = self.collection.update_one({"_id": oid}, {"$set": fields})
            return result.matched_count > 0
        except PyMongoError as exc:
            raise DatabaseUnavailableError() from exc

    def count(self, query: dict[str, Any] | None = None) -> int:
        try:
            return self.collection.count_documents(query or {})
        except PyMongoError as exc:
            raise DatabaseUnavailableError() from exc


class AppendOnlyRepository(BaseRepository):
    """
    Subclase de repositorio estrictamente de solo inserción (append-only).
    Garantiza integridad e inalterabilidad histórica de los registros (OWASP A01 / A04 / A08).
    """

    def update_by_id(self, record_id: str | ObjectId, fields: dict[str, Any]) -> bool:
        raise ImmutabilityViolationError(
            f"No se permite modificar registros en la colección inalterable '{self.collection_name}'."
        )

    def delete_by_id(self, record_id: str | ObjectId) -> bool:
        raise ImmutabilityViolationError(
            f"No se permite eliminar registros en la colección inalterable '{self.collection_name}'."
        )
