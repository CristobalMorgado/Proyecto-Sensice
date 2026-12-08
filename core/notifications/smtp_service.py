"""
Servicio centralizado de envío de correos electrónicos vía SMTP sobre TLS (puerto 587).
Incluye reintentos controlados y captura segura de excepciones para no interrumpir
la disponibilidad del sistema (99,5% RNF10 / OWASP A05).
"""

from __future__ import annotations

import logging
import smtplib
import time
from email.message import EmailMessage

from django.conf import settings

app_logger = logging.getLogger("sensice.app")
security_logger = logging.getLogger("sensice.security")


class SmtpNotificationService:
    """Despacha correos HTML + texto plano mediante STARTTLS con reintento controlado."""

    @staticmethod
    def is_configured() -> bool:
        cfg = settings.SENSICE
        return bool(cfg.get("SMTP_HOST") and cfg.get("SMTP_USER") and cfg.get("SMTP_PASSWORD"))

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
        Envía correo a una lista de destinatarios.
        Retorna (exito: bool, intentos_realizados: int).
        """
        clean_recipients = [r.strip().lower() for r in recipients if r and r.strip()]
        if not clean_recipients:
            return False, 0

        if not cls.is_configured():
            app_logger.warning(
                "SMTP no configurado en .env; correo '%s' omitido en modo desarrollo.",
                subject,
            )
            return False, 0

        cfg = settings.SENSICE
        from_email = cfg.get("SMTP_FROM_EMAIL") or cfg["SMTP_USER"]

        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = from_email
        message["To"] = ", ".join(clean_recipients)
        message.set_content(plain_body)
        if html_body:
            message.add_alternative(html_body, subtype="html")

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
                    subject,
                    len(clean_recipients),
                    attempts,
                )
                return True, attempts
            except (smtplib.SMTPException, OSError) as exc:
                security_logger.error(
                    "Error SMTP en intento %d/%d para '%s': %s",
                    attempt,
                    max_retries,
                    subject,
                    exc.__class__.__name__,
                )
                if attempt < max_retries:
                    time.sleep(retry_delay_seconds)

        return False, attempts
