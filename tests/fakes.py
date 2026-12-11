"""
Doble de prueba en memoria compatible con la interfaz PyMongo utilizada por SensIce.
Permite ejecutar pruebas unitarias e integración rápida sin depender de red ni tocar Atlas.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import re
from typing import Any
from unittest.mock import patch

from bson import ObjectId
from pymongo import DESCENDING


@dataclass
class _InsertResult:
    inserted_id: ObjectId


@dataclass
class _UpdateResult:
    matched_count: int
    modified_count: int


def _get_nested(doc: dict[str, Any], dotted_key: str) -> Any:
    current: Any = doc
    for part in dotted_key.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _set_nested(doc: dict[str, Any], dotted_key: str, value: Any) -> None:
    parts = dotted_key.split(".")
    current = doc
    for part in parts[:-1]:
        nxt = current.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            current[part] = nxt
        current = nxt
    current[parts[-1]] = deepcopy(value)


def _matches_query(doc: dict[str, Any], query: dict[str, Any]) -> bool:
    for key, expected in query.items():
        actual = _get_nested(doc, key) if "." in key else doc.get(key)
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
                    if "." in key:
                        _set_nested(doc, key, value)
                    else:
                        doc[key] = deepcopy(value)
                for key, delta in update.get("$inc", {}).items():
                    doc[key] = doc.get(key, 0) + delta
                return _UpdateResult(matched_count=1, modified_count=1)
        return _UpdateResult(matched_count=0, modified_count=0)

    def update_many(self, query: dict[str, Any], update: dict[str, Any]) -> _UpdateResult:
        matched = 0
        for doc in self._docs:
            if _matches_query(doc, query):
                for key, value in update.get("$set", {}).items():
                    if "." in key:
                        _set_nested(doc, key, value)
                    else:
                        doc[key] = deepcopy(value)
                for key, delta in update.get("$inc", {}).items():
                    doc[key] = doc.get(key, 0) + delta
                matched += 1
        return _UpdateResult(matched_count=matched, modified_count=matched)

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


def login_with_2fa(
    client: Any,
    email: str,
    password: str,
    *,
    next_url: str = "",
    csrf_token: str | None = None,
):
    """
    Ejecuta el flujo completo de autenticación en 2 pasos (contraseña + código OTP de 6 dígitos)
    interceptando el correo en memoria para no disparar tráfico SMTP real durante las pruebas.
    """
    captured_codes: list[str] = []

    def _capture_otp_email(*, recipients, subject, plain_body, html_body=None, **kwargs):
        match = re.search(r"\b(\d{6})\b", plain_body)
        if match:
            captured_codes.append(match.group(1))
        return True, 1

    payload: dict[str, str] = {"email": email, "password": password}
    if next_url:
        payload["next"] = next_url
    if csrf_token:
        payload["csrfmiddlewaretoken"] = csrf_token

    with patch(
        "core.notifications.smtp_service.SmtpNotificationService.send_email",
        side_effect=_capture_otp_email,
    ):
        step1_res = client.post("/login/", payload)

    if step1_res.status_code != 302 or "/login/verificar-codigo/" not in step1_res["Location"]:
        return step1_res

    if not captured_codes:
        raise AssertionError("No se emitió ningún código OTP de 6 dígitos tras validar credenciales.")

    otp_payload: dict[str, str] = {"otp_code": captured_codes[-1]}
    if csrf_token:
        client.get("/login/verificar-codigo/")
        otp_payload["csrfmiddlewaretoken"] = client.cookies["sensice_csrftoken"].value

    return client.post("/login/verificar-codigo/", otp_payload)
