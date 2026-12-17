"""
Servicios de dominio del módulo de cuentas:
- AuthService: autenticación segura con Argon2id, anti-timing, anti-enumeración y rate limiting.
- PasswordResetService: recuperación vía token firmado HMAC con expiración (15 min) y un solo uso.
- OperatorService: administración exclusiva de cuentas para rol ADMIN sin borrado físico.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from django.conf import settings
from django.core.signing import BadSignature, SignatureExpired, TimestampSigner
from django.template.loader import render_to_string

from apps.accounts.repositories import UsuarioRepository
from core.exceptions import (
    AuthenticationError,
    AuthorizationError,
    DomainValidationError,
    ResourceNotFoundError,
)
from core.notifications.smtp_service import SmtpNotificationService
from core.security.hashing import hash_password, verify_password
from core.security.permissions import serialize_public_user
from core.security.rate_limit import LoginRateLimiter, login_rate_limiter
from core.security.validators import validate_email_format, validate_password_strength
from core.time_utils import to_utc_iso

security_logger = logging.getLogger("sensice.security")

# Hash ficticio para equiparar tiempo de cómputo cuando el correo no existe (anti timing attack)
_DUMMY_PASSWORD_HASH = hash_password("SensIceTimingDefense#2026")


def _format_user_for_api(doc: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(doc["_id"]),
        "nombre": doc["nombre"],
        "email": doc["email"],
        "rol": doc["rol"],
        "activo": bool(doc["activo"]),
        "creado_en": to_utc_iso(doc.get("creado_en")),
    }


class AuthService:
    """Gestiona inicio y cierre de sesión seguros (OWASP A07)."""

    def __init__(
        self,
        user_repo: UsuarioRepository | None = None,
        rate_limiter: LoginRateLimiter | None = None,
    ) -> None:
        self.user_repo = user_repo or UsuarioRepository()
        self.rate_limiter = rate_limiter or login_rate_limiter

    def authenticate(self, *, email: str, password: str, client_ip: str) -> dict[str, Any]:
        clean_email = (email or "").strip().lower()
        raw_password = password or ""

        if not clean_email or not raw_password:
            raise AuthenticationError("Ingresa tu correo electrónico y contraseña.")

        blocked, remaining = self.rate_limiter.is_blocked(client_ip, clean_email)
        if blocked:
            security_logger.warning(
                "Login bloqueado por rate-limit: ip=%s email=%s restante=%ss",
                client_ip,
                clean_email,
                remaining,
            )
            minutes = max(1, (remaining + 59) // 60)
            raise AuthenticationError(
                f"Demasiados intentos fallidos. Intenta nuevamente en {minutes} minuto(s).",
                http_status=429,
            )

        user_doc = self.user_repo.find_by_email(clean_email)
        if not user_doc:
            verify_password(raw_password, _DUMMY_PASSWORD_HASH)
            self.rate_limiter.record_failure(client_ip, clean_email)
            security_logger.warning("Intento de login fallido (correo desconocido): ip=%s", client_ip)
            raise AuthenticationError("Correo electrónico o contraseña incorrectos.")

        if not verify_password(raw_password, user_doc.get("password_hash", "")):
            self.rate_limiter.record_failure(client_ip, clean_email)
            security_logger.warning(
                "Intento de login fallido (clave incorrecta): ip=%s user=%s",
                client_ip,
                clean_email,
            )
            raise AuthenticationError("Correo electrónico o contraseña incorrectos.")

        if not user_doc.get("activo", False):
            security_logger.warning(
                "Intento de ingreso a cuenta desactivada: ip=%s user=%s",
                client_ip,
                clean_email,
            )
            raise AuthenticationError(
                "Tu cuenta se encuentra desactivada. Contacta al administrador de la clínica."
            )

        self.rate_limiter.reset(client_ip, clean_email)
        security_logger.info(
            "Inicio de sesión exitoso: user=%s rol=%s ip=%s",
            user_doc["email"],
            user_doc["rol"],
            client_ip,
        )
        return serialize_public_user(user_doc)

    @staticmethod
    def start_session(request, public_user: dict[str, Any]) -> None:
        """Rota la sesión para mitigar Session Fixation (OWASP A07)."""
        request.session.flush()
        request.session["sensice_user_id"] = public_user["id"]
        request.session["sensice_session_version"] = public_user["session_version"]
        request.sensice_user = public_user
        request._sensice_user_resolved = True

    @staticmethod
    def end_session(request, client_ip: str = "") -> None:
        user = getattr(request, "sensice_user", None)
        if user:
            security_logger.info("Cierre de sesión: user=%s ip=%s", user["email"], client_ip)
        request.session.flush()
        request.sensice_user = None
        request._sensice_user_resolved = True


def mask_email_address(email: str) -> str:
    """Enmascara el correo destino para mostrarlo en la pantalla 2FA sin exponerlo completo."""
    clean = (email or "").strip().lower()
    if "@" not in clean:
        return "***"
    local, domain = clean.split("@", 1)
    if len(local) <= 2:
        masked_local = f"{local[0]}***" if local else "***"
    else:
        masked_local = f"{local[:2]}***{local[-1]}"
    return f"{masked_local}@{domain}"


class TwoFactorService:
    """
    Autenticación de Doble Factor (2FA) mediante código OTP de 6 dígitos enviado por correo (HTTPS / SMTP):
    - Generación CSPRNG (secrets.randbelow) y hash HMAC-SHA256 ligado a SECRET_KEY + usuario + nonce.
    - Tiempo de vida estricto de 60 segundos (1 minuto), un solo uso y bloqueo al 3° intento fallido.
    """

    OTP_REGEX = re.compile(r"^\d{6}$")

    def __init__(self, user_repo: UsuarioRepository | None = None) -> None:
        self.user_repo = user_repo or UsuarioRepository()

    @staticmethod
    def _ensure_utc(dt: datetime | None) -> datetime | None:
        if not isinstance(dt, datetime):
            return None
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)

    @staticmethod
    def _hash_otp(*, user_id: str, nonce: str, code: str) -> str:
        secret = (settings.SECRET_KEY or "sensice-2fa-fallback").encode("utf-8")
        message = f"sensice-2fa:{user_id}:{nonce}:{code}".encode("utf-8")
        return hmac.new(secret, message, hashlib.sha256).hexdigest()

    def issue_challenge(
        self,
        *,
        user_id: str,
        enforce_cooldown: bool = False,
        client_ip: str = "",
    ) -> dict[str, Any]:
        """Genera un código de 6 dígitos, persiste su HMAC con TTL de 60s y lo envía por correo."""
        user_doc = self.user_repo.find_by_id(user_id)
        if not user_doc or not user_doc.get("activo", False):
            raise AuthenticationError("La sesión de verificación no es válida. Inicia sesión nuevamente.")

        now_utc = datetime.now(timezone.utc)
        ttl_seconds = int(settings.SENSICE.get("TWO_FACTOR_TTL_SECONDS", 60))
        cooldown_seconds = int(settings.SENSICE.get("TWO_FACTOR_RESEND_COOLDOWN_SECONDS", 20))

        existing = user_doc.get("otp_2fa")
        if enforce_cooldown:
            last_sent_raw = (
                existing.get("enviado_en")
                if isinstance(existing, dict) and existing.get("enviado_en")
                else user_doc.get("otp_2fa_last_sent_en")
            )
            sent_at = self._ensure_utc(last_sent_raw)
            if sent_at is not None:
                elapsed = (now_utc - sent_at).total_seconds()
                if elapsed < cooldown_seconds:
                    wait_left = max(1, int(cooldown_seconds - elapsed))
                    raise DomainValidationError(
                        f"Espera {wait_left} segundo(s) antes de solicitar un nuevo código."
                    )

        otp_code = f"{secrets.randbelow(1_000_000):06d}"
        nonce = secrets.token_hex(16)
        uid_str = str(user_doc["_id"])

        clinic_name = settings.SENSICE["CLINIC_NAME"]
        plain_body = (
            f"Hola {user_doc['nombre']},\n\n"
            f"Tu código de verificación de 6 dígitos para iniciar sesión en SensIce ({clinic_name}) es:\n\n"
            f"    {otp_code}\n\n"
            f"Este código expira en {ttl_seconds} segundos (1 minuto) y es de un solo uso.\n"
            "Si no intentaste iniciar sesión, ignora este mensaje."
        )
        html_body = render_to_string(
            "emails/login_2fa_code.html",
            {
                "nombre": user_doc["nombre"],
                "clinic_name": clinic_name,
                "otp_code": otp_code,
                "ttl_seconds": ttl_seconds,
            },
        )

        sent, _ = SmtpNotificationService.send_email(
            recipients=[user_doc["email"]],
            subject="[SensIce] Código de verificación de acceso",
            plain_body=plain_body,
            html_body=html_body,
        )
        if not sent:
            self.user_repo.clear_2fa_challenge(user_doc["_id"])
            security_logger.error(
                "Fallo despacho de código 2FA (transporte=%s) para user=%s ip=%s",
                SmtpNotificationService.active_transport(),
                user_doc["email"],
                client_ip,
            )
            raise AuthenticationError(
                "No fue posible enviar el código de verificación a tu correo. Intenta nuevamente."
            )

        # Se calcula la ventana exacta de 60s al confirmar el envío SMTP (no antes)
        sent_utc = datetime.now(timezone.utc)
        expira_en = sent_utc + timedelta(seconds=ttl_seconds)
        challenge_doc = {
            "hash": self._hash_otp(user_id=uid_str, nonce=nonce, code=otp_code),
            "nonce": nonce,
            "expira_en": expira_en,
            "enviado_en": sent_utc,
            "intentos": 0,
        }
        self.user_repo.set_2fa_challenge(user_doc["_id"], challenge_doc)

        security_logger.info(
            "Código 2FA emitido y enviado por correo: user=%s ip=%s ttl=%ss",
            user_doc["email"],
            client_ip,
            ttl_seconds,
        )
        return {
            "nonce": nonce,
            "masked_email": mask_email_address(user_doc["email"]),
            "remaining_seconds": ttl_seconds,
        }

    def get_challenge_context(self, *, user_id: str, session_nonce: str) -> dict[str, Any] | None:
        """Retorna correo enmascarado y segundos restantes del desafío pendiente, o None si el usuario no es válido."""
        user_doc = self.user_repo.find_by_id(user_id)
        if not user_doc or not user_doc.get("activo", False):
            return None

        masked = mask_email_address(user_doc["email"])
        challenge = user_doc.get("otp_2fa")
        if not isinstance(challenge, dict) or challenge.get("nonce") != session_nonce:
            return {
                "masked_email": masked,
                "remaining_seconds": 0,
            }

        expira_en = self._ensure_utc(challenge.get("expira_en"))
        now_utc = datetime.now(timezone.utc)
        remaining = 0
        if expira_en is not None and expira_en > now_utc:
            remaining = int((expira_en - now_utc).total_seconds())

        return {
            "masked_email": masked,
            "remaining_seconds": remaining,
        }

    def verify_challenge(
        self,
        *,
        user_id: str,
        session_nonce: str,
        raw_code: str,
        client_ip: str = "",
    ) -> dict[str, Any]:
        """Valida los 6 dígitos en tiempo constante dentro del minuto permitido."""
        normalized_code = re.sub(r"[\s-]+", "", raw_code or "")
        if not self.OTP_REGEX.match(normalized_code):
            raise DomainValidationError("Ingresa un código numérico válido de 6 dígitos.")

        user_doc = self.user_repo.find_by_id(user_id)
        if not user_doc or not user_doc.get("activo", False):
            raise AuthenticationError("La sesión de verificación expiró. Vuelve a iniciar sesión.")

        challenge = user_doc.get("otp_2fa")
        if not isinstance(challenge, dict) or challenge.get("nonce") != session_nonce:
            raise AuthenticationError(
                "No hay un código activo o ya expiró. Solicita un nuevo código."
            )

        now_utc = datetime.now(timezone.utc)
        expira_en = self._ensure_utc(challenge.get("expira_en"))
        if expira_en is None or now_utc > expira_en:
            self.user_repo.clear_2fa_challenge(user_doc["_id"])
            security_logger.warning(
                "Código 2FA expirado (>60s) para user=%s ip=%s",
                user_doc["email"],
                client_ip,
            )
            raise DomainValidationError(
                "El código expiró (superó el tiempo máximo de 1 minuto). Solicita un nuevo código."
            )

        max_attempts = int(settings.SENSICE.get("TWO_FACTOR_MAX_ATTEMPTS", 3))
        intentos = int(challenge.get("intentos", 0))
        if intentos >= max_attempts:
            self.user_repo.clear_2fa_challenge(user_doc["_id"])
            raise DomainValidationError(
                "Código anulado por exceso de intentos. Solicita un nuevo código."
            )

        expected_hash = self._hash_otp(
            user_id=str(user_doc["_id"]),
            nonce=session_nonce,
            code=normalized_code,
        )
        stored_hash = str(challenge.get("hash", ""))

        if not hmac.compare_digest(expected_hash, stored_hash):
            new_attempts = intentos + 1
            if new_attempts >= max_attempts:
                self.user_repo.clear_2fa_challenge(user_doc["_id"])
                security_logger.warning(
                    "Código 2FA invalidado tras %d intentos fallidos: user=%s ip=%s",
                    new_attempts,
                    user_doc["email"],
                    client_ip,
                )
                raise DomainValidationError(
                    "Código incorrecto. Se alcanzó el límite de 3 intentos; solicita un nuevo código."
                )

            updated_challenge = dict(challenge)
            updated_challenge["intentos"] = new_attempts
            self.user_repo.set_2fa_challenge(user_doc["_id"], updated_challenge)
            remaining_tries = max_attempts - new_attempts
            security_logger.warning(
                "Intento 2FA fallido (%d/%d): user=%s ip=%s",
                new_attempts,
                max_attempts,
                user_doc["email"],
                client_ip,
            )
            raise DomainValidationError(
                f"Código incorrecto. Te queda(n) {remaining_tries} intento(s) antes de que se anule."
            )

        # Éxito: invalidar código inmediatamente (Single-Use) y retornar usuario público
        self.user_repo.clear_2fa_challenge(user_doc["_id"])
        security_logger.info(
            "Verificación 2FA exitosa: user=%s rol=%s ip=%s",
            user_doc["email"],
            user_doc["rol"],
            client_ip,
        )
        return serialize_public_user(user_doc)


class PasswordResetService:
    """Recuperación de contraseña mediante token temporal firmado enviado por correo (HTTPS / SMTP)."""

    TOKEN_SALT = "sensice-password-reset-v1"

    def __init__(self, user_repo: UsuarioRepository | None = None) -> None:
        self.user_repo = user_repo or UsuarioRepository()
        self.signer = TimestampSigner(salt=self.TOKEN_SALT)

    @staticmethod
    def _fingerprint(user_doc: dict[str, Any]) -> str:
        pwd_hash = user_doc.get("password_hash", "")
        hash_digest = hashlib.sha256(pwd_hash.encode("utf-8")).hexdigest()[:12]
        version = int(user_doc.get("session_version", 1))
        return f"{user_doc['_id']}|{version}|{hash_digest}"

    def generate_token(self, user_doc: dict[str, Any]) -> str:
        return self.signer.sign(self._fingerprint(user_doc))

    def verify_token(self, token: str) -> dict[str, Any]:
        max_age = settings.SENSICE.get("PASSWORD_RESET_TOKEN_MAX_AGE", 900)
        try:
            unsigned = self.signer.unsign(token, max_age=max_age)
            user_id, version_str, hash_tail = unsigned.split("|")
        except SignatureExpired as exc:
            raise DomainValidationError(
                "El enlace de recuperación expiró. Solicita uno nuevo."
            ) from exc
        except (BadSignature, ValueError) as exc:
            raise DomainValidationError("El enlace de recuperación es inválido.") from exc

        user_doc = self.user_repo.find_by_id(user_id)
        if not user_doc or not user_doc.get("activo", False):
            raise DomainValidationError("El enlace de recuperación ya no es válido.")

        expected = self._fingerprint(user_doc)
        if expected != f"{user_id}|{version_str}|{hash_tail}":
            raise DomainValidationError("Este enlace de recuperación ya fue utilizado o invalidado.")

        return user_doc

    def request_reset(self, *, email: str, base_url: str) -> dict[str, Any]:
        """
        Siempre retorna éxito genérico al frontend para no revelar si el correo existe.
        """
        clean_email = validate_email_format(email)
        user_doc = self.user_repo.find_by_email(clean_email)

        if not user_doc or not user_doc.get("activo", False):
            security_logger.info("Solicitud de recuperación ignorada para correo no activo/inexistente.")
            return {"dispatched": False}

        token = self.generate_token(user_doc)
        reset_url = f"{base_url.rstrip('/')}/recuperar-clave/{token}/"

        clinic_name = settings.SENSICE["CLINIC_NAME"]
        plain_body = (
            f"Hola {user_doc['nombre']},\n\n"
            f"Recibimos una solicitud para restablecer tu contraseña en SensIce ({clinic_name}).\n"
            f"Ingresa al siguiente enlace (válido por 15 minutos):\n{reset_url}\n\n"
            "Si no solicitaste este cambio, ignora este mensaje."
        )
        html_body = render_to_string(
            "emails/password_reset.html",
            {
                "nombre": user_doc["nombre"],
                "clinic_name": clinic_name,
                "reset_url": reset_url,
            },
        )

        sent, _ = SmtpNotificationService.send_email(
            recipients=[user_doc["email"]],
            subject=f"[SensIce] Recuperación de contraseña — {clinic_name}",
            plain_body=plain_body,
            html_body=html_body,
        )

        return {"dispatched": sent}

    def confirm_reset(self, *, token: str, new_password: str, confirm_password: str) -> None:
        user_doc = self.verify_token(token)
        if new_password != confirm_password:
            raise DomainValidationError("Las contraseñas ingresadas no coinciden.")
        validate_password_strength(new_password)

        self.user_repo.update_password_hash(user_doc["_id"], hash_password(new_password))
        security_logger.info("Contraseña restablecida mediante token para %s.", user_doc["email"])


class OperatorService:
    """Administración de cuentas de operadores exclusiva del rol ADMIN."""

    def __init__(self, user_repo: UsuarioRepository | None = None) -> None:
        self.user_repo = user_repo or UsuarioRepository()

    def list_accounts(self) -> list[dict[str, Any]]:
        return [_format_user_for_api(doc) for doc in self.user_repo.list_all()]

    def create_operator(
        self,
        *,
        nombre: str,
        email: str,
        password: str,
        actor_admin: dict[str, Any],
    ) -> dict[str, Any]:
        clean_name = (nombre or "").strip()
        if len(clean_name) < 2 or len(clean_name) > 120:
            raise DomainValidationError("El nombre debe tener entre 2 y 120 caracteres.")

        clean_email = validate_email_format(email)
        validate_password_strength(password)

        if self.user_repo.find_by_email(clean_email):
            raise DomainValidationError("Ya existe una cuenta registrada con ese correo electrónico.")

        new_id = self.user_repo.create_user(
            nombre=clean_name,
            email=clean_email,
            password_hash=hash_password(password),
            rol="OPERADOR",
            activo=True,
        )
        created = self.user_repo.find_by_id(new_id)
        security_logger.info(
            "ADMIN %s creó operador %s.", actor_admin["email"], clean_email
        )
        return _format_user_for_api(created)

    def update_account(
        self,
        user_id: str,
        *,
        nombre: str | None = None,
        email: str | None = None,
        new_password: str | None = None,
        actor_admin: dict[str, Any],
    ) -> dict[str, Any]:
        target = self.user_repo.find_by_id(user_id)
        if not target:
            raise ResourceNotFoundError("La cuenta de usuario solicitada no existe.")

        clean_name = None
        if nombre is not None:
            clean_name = nombre.strip()
            if len(clean_name) < 2 or len(clean_name) > 120:
                raise DomainValidationError("El nombre debe tener entre 2 y 120 caracteres.")

        clean_email = None
        if email is not None:
            clean_email = validate_email_format(email)
            existing = self.user_repo.find_by_email(clean_email)
            if existing and str(existing["_id"]) != str(target["_id"]):
                raise DomainValidationError("Ese correo ya está asignado a otra cuenta.")

        if clean_name is not None or clean_email is not None:
            self.user_repo.update_user_profile(
                target["_id"], nombre=clean_name, email=clean_email
            )

        if new_password:
            validate_password_strength(new_password)
            self.user_repo.update_password_hash(target["_id"], hash_password(new_password))
            security_logger.info(
                "ADMIN %s restableció la contraseña de %s.",
                actor_admin["email"],
                clean_email or target["email"],
            )

        updated = self.user_repo.find_by_id(target["_id"])
        security_logger.info(
            "ADMIN %s actualizó la cuenta %s.", actor_admin["email"], updated["email"]
        )
        return _format_user_for_api(updated)

    def toggle_active_status(
        self, user_id: str, *, actor_admin: dict[str, Any]
    ) -> dict[str, Any]:
        target = self.user_repo.find_by_id(user_id)
        if not target:
            raise ResourceNotFoundError("La cuenta solicitada no existe.")

        if str(target["_id"]) == actor_admin["id"]:
            raise AuthorizationError("No puedes desactivar tu propia cuenta de administrador.")

        if target["rol"] == "ADMIN" and target["activo"]:
            active_admins = self.user_repo.count({"rol": "ADMIN", "activo": True})
            if active_admins <= 1:
                raise AuthorizationError(
                    "Debe permanecer al menos una cuenta ADMIN activa en el sistema."
                )

        new_status = not bool(target["activo"])
        self.user_repo.set_active_status(target["_id"], new_status)
        updated = self.user_repo.find_by_id(target["_id"])

        security_logger.info(
            "ADMIN %s cambió estado de %s a %s.",
            actor_admin["email"],
            updated["email"],
            "ACTIVO" if new_status else "INACTIVO",
        )
        return _format_user_for_api(updated)
