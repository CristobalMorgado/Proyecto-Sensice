"""
Jerarquía de excepciones de dominio y manejador seguro para DRF.
Evita exponer trazas internas del servidor al cliente (OWASP A05).
"""

from __future__ import annotations

import logging
from typing import Any

from rest_framework import status
from rest_framework.response import Response

security_logger = logging.getLogger("sensice.security")
app_logger = logging.getLogger("sensice.app")


class SensIceError(Exception):
    """Excepción base heredable para todos los errores de negocio de SensIce."""

    default_message = "Error interno procesando la solicitud."
    http_status = status.HTTP_500_INTERNAL_SERVER_ERROR

    def __init__(self, message: str | None = None, http_status: int | None = None) -> None:
        super().__init__(message or self.default_message)
        self.message = message or self.default_message
        if http_status is not None:
            self.http_status = http_status


class DomainValidationError(SensIceError):
    """Error de validación de entrada o regla de negocio."""

    default_message = "Los datos proporcionados no son válidos."
    http_status = status.HTTP_400_BAD_REQUEST


class AuthenticationError(SensIceError):
    """Error de autenticación (credenciales o API Key inválidas)."""

    default_message = "No fue posible autenticar la solicitud."
    http_status = status.HTTP_401_UNAUTHORIZED


class AuthorizationError(SensIceError):
    """Error de control de acceso basado en roles (RBAC)."""

    default_message = "No tienes permisos para realizar esta acción."
    http_status = status.HTTP_403_FORBIDDEN


class ResourceNotFoundError(SensIceError):
    """Recurso inexistente."""

    default_message = "El recurso solicitado no existe."
    http_status = status.HTTP_404_NOT_FOUND


class ImmutabilityViolationError(SensIceError):
    """Intento de modificar o eliminar registros de bitácora inalterable (RNF03)."""

    default_message = "Operación denegada: la bitácora histórica es inalterable."
    http_status = status.HTTP_403_FORBIDDEN


class DatabaseUnavailableError(SensIceError):
    """Fallo controlado de conectividad con MongoDB Atlas."""

    default_message = "Servicio de datos temporalmente no disponible."
    http_status = status.HTTP_503_SERVICE_UNAVAILABLE


def sensice_exception_handler(exc: Exception, context: dict[str, Any]) -> Response:
    """
    Manejador centralizado de errores DRF.
    Registra excepciones internamente y responde mensajes limpios sin stack traces.
    """
    from rest_framework.views import exception_handler as drf_exception_handler

    if isinstance(exc, SensIceError):
        if exc.http_status in {status.HTTP_401_UNAUTHORIZED, status.HTTP_403_FORBIDDEN}:
            security_logger.warning("Acceso denegado (%s): %s", exc.http_status, exc.message)
        else:
            app_logger.warning("Error de dominio (%s): %s", exc.http_status, exc.message)
        return Response({"detail": exc.message}, status=exc.http_status)

    response = drf_exception_handler(exc, context)
    if response is not None:
        return response

    app_logger.exception("Excepción no controlada en API: %s", exc.__class__.__name__)
    return Response(
        {"detail": "Ocurrió un error interno. Intenta nuevamente más tarde."},
        status=status.HTTP_500_INTERNAL_SERVER_ERROR,
    )
