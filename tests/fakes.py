"""
Doble de prueba en memoria compatible con la interfaz PyMongo utilizada por SensIce.
Permite ejecutar pruebas unitarias e integración rápida sin depender de red ni tocar Atlas.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from bson import ObjectId
from pymongo import DESCENDING


@dataclass
class _InsertResult:
    inserted_id: ObjectId


@dataclass
class _UpdateResult:
    matched_count: int
    modified_count: int


def _matches_query(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    for key, expected in query.items():
        actual = doc.get(key)
        if isinstance(expected, dict):
            for op, operand in expected.items():
                if op == "$gte" and (actual is None or actual < operand):
                    return False
                if op == "$lte" and (actual is None or actual > operand):
                    return False
                if op == "$gt" and (actual is None or actual <= operand):
                    return False
                if op == "$lt" and (actual is None or actual >= operand):
                    return False
                if op == "$ne" and actual == operand:
                    return False
                if op == "$in" and actual not in operand:
                    return False
        else:
            if actual != expected:
                return False
    return True


class FakeCursor:
    """Simula el cursor encadenable de PyMongo (sort + limit + iteración)."""

    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self._docs = docs

    def sort(self, spec: list[tuple[str, int]]) -> FakeCursor:
        result = list(self._docs)
        for field, direction in reversed(spec):
            result.sort(
                key=lambda item: (item.get(field) is None, item.get(field)),
                reverse=(direction == DESCENDING),
            )
        self._docs = result
        return self

    def limit(self, count: int) -> FakeCursor:
        self._docs = self._docs[:count]
        return self

    def __iter__(self):
        return iter(deepcopy(self._docs))


class FakeCollection:
    """Simula una colección PyMongo con soporte de índices y operaciones atómicas."""

    def __init__(self, name: str) -> None:
        self.name = name
        self._docs: list[dict[str, Any]] = []
        self._indexes: list[dict[str, Any]] = [{"name": "_id_", "key": [("_id", 1)]}]

    def insert_one(self, document: dict[str, Any]) -> _InsertResult:
        doc = deepcopy(document)
        doc.setdefault("_id", ObjectId())
        self._docs.append(doc)
        return _InsertResult(inserted_id=doc["_id"])

    def find_one(self, query: dict[str, Any] | None = None) -> dict[str, Any] | None:
        q = query or {}
        for doc in self._docs:
            if _matches_query(doc, q):
                return deepcopy(doc)
        return None

    def find(self, query: dict[str, Any] | None = None) -> FakeCursor:
        q = query or {}
        matched = [doc for doc in self._docs if _matches_query(doc, q)]
        return FakeCursor(matched)

    def update_one(self, query: dict[str, Any], update: dict[str, Any]) -> _UpdateResult:
        for doc in self._docs:
            if _matches_query(doc, query):
                for key, value in update.get("$set", {}).items():
                    doc[key] = deepcopy(value)
                for key, delta in update.get("$inc", {}).items():
                    doc[key] = doc.get(key, 0) + delta
                return _UpdateResult(matched_count=1, modified_count=1)
        return _UpdateResult(matched_count=0, modified_count=0)

    def count_documents(self, query: dict[str, Any] | None = None) -> int:
        q = query or {}
        return sum(1 for doc in self._docs if _matches_query(doc, q))

    def create_indexes(self, index_models: list[Any]) -> list[str]:
        created_names: list[str] = []
        existing_names = {idx["name"] for idx in self._indexes}
        for model in index_models:
            doc = model.document
            name = doc.get("name", "idx_custom")
            if name not in existing_names:
                self._indexes.append({"name": name, "key": list(doc.get("key", {}).items())})
                existing_names.add(name)
            created_names.append(name)
        return created_names

    def list_indexes(self) -> list[dict[str, Any]]:
        return deepcopy(self._indexes)


class FakeMongoDatabase:
    """Simula la base de datos sensice_db de MongoDB Atlas para pruebas."""

    def __init__(self) -> None:
        self._collections: dict[str, FakeCollection] = {}
        self.validators: dict[str, dict[str, Any]] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        if name not in self._collections:
            self._collections[name] = FakeCollection(name)
        return self._collections[name]

    def list_collection_names(self) -> list[str]:
        return list(self._collections.keys())

    def create_collection(self, name: str, **kwargs: Any) -> FakeCollection:
        col = self[name]
        if "validator" in kwargs:
            self.validators[name] = kwargs["validator"]
        return col

    def command(self, name: str, *args: Any, **kwargs: Any) -> dict[str, Any]:
        if name == "ping":
            return {"ok": 1.0}
        if name == "collMod" and args:
            col_name = args[0]
            if "validator" in kwargs:
                self.validators[col_name] = kwargs["validator"]
            return {"ok": 1.0}
        return {"ok": 1.0}
