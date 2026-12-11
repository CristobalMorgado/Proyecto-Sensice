"""Repositorio de usuarios en MongoDB Atlas (colección: usuarios)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from bson import ObjectId
from pymongo import ASCENDING

from core.db.base_repository import BaseRepository


class UsuarioRepository(BaseRepository):
    """Gestiona la persistencia de cuentas ADMIN y OPERADOR sin borrado físico."""

    collection_name = "usuarios"

    def find_by_email(self, email: str) -> dict[str, Any] | None:
        normalized = (email or "").strip().lower()
        return self.find_one({"email": normalized})

    def list_all(self) -> list[dict[str, Any]]:
        return self.find_many(sort=[("rol", ASCENDING), ("nombre", ASCENDING)])

    def list_active_alert_recipients(self) -> list[dict[str, Any]]:
        """Retorna todas las cuentas activas que deben recibir alertas por correo electrónico."""
        return self.find_many(query={"activo": True}, sort=[("rol", ASCENDING)])

    def create_user(
        self,
        *,
        nombre: str,
        email: str,
        password_hash: str,
        rol: str = "OPERADOR",
        activo: bool = True,
    ) -> ObjectId:
        now = datetime.now(timezone.utc)
        document = {
            "nombre": nombre.strip(),
            "email": email.strip().lower(),
            "password_hash": password_hash,
            "rol": rol,
            "activo": bool(activo),
            "session_version": 1,
            "creado_en": now,
            "actualizado_en": now,
        }
        return self.insert_one(document)

    def update_user_profile(
        self,
        user_id: str | ObjectId,
        *,
        nombre: str | None = None,
        email: str | None = None,
    ) -> bool:
        updates: dict[str, Any] = {"actualizado_en": datetime.now(timezone.utc)}
        if nombre is not None:
            updates["nombre"] = nombre.strip()
        if email is not None:
            updates["email"] = email.strip().lower()
        return self.update_by_id(user_id, updates)

    def set_active_status(self, user_id: str | ObjectId, activo: bool) -> bool:
        """Activa o desactiva lógicamente una cuenta e incrementa session_version al desactivar."""
        oid = self.parse_object_id(user_id)
        update_doc: dict[str, Any] = {
            "$set": {"activo": bool(activo), "actualizado_en": datetime.now(timezone.utc)}
        }
        if not activo:
            update_doc["$inc"] = {"session_version": 1}
        result = self.collection.update_one({"_id": oid}, update_doc)
        return result.matched_count > 0

    def update_password_hash(self, user_id: str | ObjectId, new_password_hash: str) -> bool:
        """Actualiza el hash de contraseña e invalida sesiones anteriores inmediatamente."""
        oid = self.parse_object_id(user_id)
        result = self.collection.update_one(
            {"_id": oid},
            {
                "$set": {
                    "password_hash": new_password_hash,
                    "otp_2fa": None,
                    "actualizado_en": datetime.now(timezone.utc),
                },
                "$inc": {"session_version": 1},
            },
        )
        return result.matched_count > 0

    def set_2fa_challenge(self, user_id: str | ObjectId, challenge: dict[str, Any]) -> bool:
        """Persiste el desafío OTP 2FA hasheado (HMAC-SHA256) y la marca temporal anti-flood."""
        return self.update_by_id(
            user_id,
            {
                "otp_2fa": challenge,
                "otp_2fa_last_sent_en": challenge.get("enviado_en", datetime.now(timezone.utc)),
                "actualizado_en": datetime.now(timezone.utc),
            },
        )

    def clear_2fa_challenge(self, user_id: str | ObjectId) -> bool:
        """Invalida y elimina el desafío OTP 2FA tras su uso, expiración o exceso de intentos."""
        return self.update_by_id(
            user_id,
            {
                "otp_2fa": None,
                "actualizado_en": datetime.now(timezone.utc),
            },
        )
