"""
Servicio centralizado de envío de correos electrónicos de SensIce.
Soporta doble transporte con prioridad HTTPS:
1. Resend REST API sobre HTTPS (puerto 443) — requerido en Render Free Tier donde los
   puertos SMTP salientes (25/465/587) están bloqueados por firewall.
2. SMTP sobre STARTTLS (puerto 587) — respaldo automático para desarrollo local.

Incluye reintentos controlados y captura segura de excepciones para proteger la
disponibilidad del sistema sin exponer credenciales ni códigos en los logs (OWASP A05/A09).
"""

from __future__ import annotations

import json
import logging
import re
import smtplib
import ssl
import time
import urllib.error
import urllib.request
from email.message import EmailMessage

import certifi
from django.conf import settings

app_logger = logging.getLogger("sensice.app")
security_logger = logging.getLogger("sensice.security")

_DEFAULT_RESEND_URL = "https://api.resend.com/emails"
_DEFAULT_RESEND_FROM = "SensIce Monitoreo <onboarding@resend.dev>"
_RESEND_USER_AGENT = "SensIce/1.0 (+https://sensice-web.onrender.com)"
_RETRYABLE_HTTP_CODES = {429, 500, 502, 503, 504}
_OTP_LOG_REDACTION_RE = re.compile(r"\b\d{6}\b")


def _safe_log_subject(subject: str) -> str:
    """Enmascara posibles códigos numéricos de 6 dígitos antes de escribir logs (OWASP A09)."""
    return _OTP_LOG_REDACTION_RE.sub("******", subject or "")


class SmtpNotificationService:
    """Despacha correos HTML + texto plano vía Resend HTTPS (prioritario) o SMTP STARTTLS."""

    @staticmethod
    def _has_resend_config() -> bool:
        cfg = settings.SENSICE
        return bool(cfg.get("RESEND_API_KEY"))

    @staticmethod
    def _has_smtp_config() -> bool:
        cfg = settings.SENSICE
        return bool(cfg.get("SMTP_HOST") and cfg.get("SMTP_USER") and cfg.get("SMTP_PASSWORD"))

    @classmethod
    def active_transport(cls) -> str:
        """Retorna el transporte activo: RESEND_HTTPS, SMTP_TLS o NONE."""
        if cls._has_resend_config():
            return "RESEND_HTTPS"
        if cls._has_smtp_config():
            return "SMTP_TLS"
        return "NONE"

    @classmethod
    def is_configured(cls) -> bool:
        return cls._has_resend_config() or cls._has_smtp_config()

    @classmethod
    def send_email(
        cls,
        *,
        recipients: list[str],
        subject: str,
        plain_body: str,
        html_body: str | None = None,
        max_retries: int = 2,
        retry_delay_seconds: float = 2.0,
    ) -> tuple[bool, int]:
        """
        Envía correo a una lista de destinatarios por el transporte activo.
        Retorna (exito: bool, intentos_realizados: int).
        """
        clean_recipients = [r.strip().lower() for r in recipients if r and r.strip()]
        if not clean_recipients:
            return False, 0

        if not cls.is_configured():
            app_logger.warning(
                "Transporte de correo no configurado (ni RESEND_API_KEY ni SMTP); correo '%s' omitido.",
                _safe_log_subject(subject),
            )
            return False, 0

        if cls._has_resend_config():
            return cls._send_via_resend(
                recipients=clean_recipients,
                subject=subject,
                plain_body=plain_body,
                html_body=html_body,
                max_retries=max_retries,
                retry_delay_seconds=retry_delay_seconds,
            )

        return cls._send_via_smtp(
            recipients=clean_recipients,
            subject=subject,
            plain_body=plain_body,
            html_body=html_body,
            max_retries=max_retries,
            retry_delay_seconds=retry_delay_seconds,
        )

    @classmethod
    def _send_via_resend(
        cls,
        *,
        recipients: list[str],
        subject: str,
        plain_body: str,
        html_body: str | None,
        max_retries: int,
        retry_delay_seconds: float,
    ) -> tuple[bool, int]:
        cfg = settings.SENSICE
        api_key = cfg["RESEND_API_KEY"]
        api_url = cfg.get("RESEND_API_URL") or _DEFAULT_RESEND_URL
        from_email = cfg.get("RESEND_FROM_EMAIL") or _DEFAULT_RESEND_FROM

        payload: dict[str, object] = {
            "from": from_email,
            "to": recipients,
            "subject": subject,
            "text": plain_body,
        }
        if html_body:
            payload["html"] = html_body

        encoded_body = json.dumps(payload).encode("utf-8")
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": _RESEND_USER_AGENT,
        }
        ssl_context = ssl.create_default_context(cafile=certifi.where())
        safe_subject = _safe_log_subject(subject)

        attempts = 0
        for attempt in range(1, max_retries + 1):
            attempts = attempt
            req = urllib.request.Request(
                api_url,
                data=encoded_body,
                headers=headers,
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=15, context=ssl_context) as resp:
                    status_code = getattr(resp, "status", 200)
                    if 200 <= status_code < 300:
                        app_logger.info(
                            "Correo Resend HTTPS enviado correctamente ('%s') a %d destinatario(s) en intento %d.",
                            safe_subject,
                            len(recipients),
                            attempts,
                        )
                        return True, attempts
                    security_logger.error(
                        "Respuesta inesperada de Resend (HTTP %s) en intento %d/%d para '%s'.",
                        status_code,
                        attempt,
                        max_retries,
                        safe_subject,
                    )
            except urllib.error.HTTPError as exc:
                error_detail = ""
                try:
                    raw_err = exc.read(300).decode("utf-8", errors="replace").strip()
                    error_detail = raw_err.replace("\n", " ")[:240]
                except Exception:
                    error_detail = exc.reason or ""

                security_logger.error(
                    "Error Resend HTTPS (HTTP %d) en intento %d/%d para '%s': %s",
                    exc.code,
                    attempt,
                    max_retries,
                    safe_subject,
                    error_detail,
                )
                # Errores 4xx permanentes (clave inválida, remitente/destinatario no autorizado) no se reintentan
                if exc.code not in _RETRYABLE_HTTP_CODES:
                    return False, attempts
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                security_logger.error(
                    "Error de red Resend HTTPS en intento %d/%d para '%s': %s",
                    attempt,
                    max_retries,
                    safe_subject,
                    exc.__class__.__name__,
                )

            if attempt < max_retries:
                time.sleep(retry_delay_seconds)

        return False, attempts

    @classmethod
    def _send_via_smtp(
        cls,
        *,
        recipients: list[str],
        subject: str,
        plain_body: str,
        html_body: str | None,
        max_retries: int,
        retry_delay_seconds: float,
    ) -> tuple[bool, int]:
        cfg = settings.SENSICE
        from_email = cfg.get("SMTP_FROM_EMAIL") or cfg["SMTP_USER"]

        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = from_email
        message["To"] = ", ".join(recipients)
        message.set_content(plain_body)
        if html_body:
            message.add_alternative(html_body, subtype="html")

        safe_subject = _safe_log_subject(subject)
        attempts = 0
        for attempt in range(1, max_retries + 1):
            attempts = attempt
            try:
                with smtplib.SMTP(cfg["SMTP_HOST"], int(cfg["SMTP_PORT"]), timeout=15) as server:
                    server.ehlo()
                    if cfg.get("SMTP_USE_TLS", True):
                        server.starttls()
                        server.ehlo()
                    server.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
                    server.send_message(message)

                app_logger.info(
                    "Correo SMTP enviado correctamente ('%s') a %d destinatario(s) en intento %d.",
                    safe_subject,
                    len(recipients),
                    attempts,
                )
                return True, attempts
            except (smtplib.SMTPException, OSError) as exc:
                security_logger.error(
                    "Error SMTP en intento %d/%d para '%s': %s",
                    attempt,
                    max_retries,
                    safe_subject,
                    exc.__class__.__name__,
                )
                if attempt < max_retries:
                    time.sleep(retry_delay_seconds)

        return False, attempts
