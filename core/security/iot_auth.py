"""
Autenticación criptográfica para nodos IoT (Arduino UNO R4 WiFi) mediante cabecera HTTP X-API-Key.
Cumple OWASP A01, A02, A07 y A09: el nodo IoT solo puede enviar telemetría y consultar su frecuencia asignada.
"""

from __future__ import annotations

import logging

from rest_framework import exceptions as drf_exceptions
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import BasePermission

from core.security.hashing import hash_api_key, verify_api_key
from core.security.permissions import get_client_ip

security_logger = logging.getLogger("sensice.security")


def extract_api_key(request) -> str:
    """Extrae la API Key desde 'X-API-Key' o 'Authorization: Api-Key <clave>'."""
    header_key = (request.META.get("HTTP_X_API_KEY") or "").strip()
    if header_key:
        return header_key

    auth_header = (request.META.get("HTTP_AUTHORIZATION") or "").strip()
    if auth_header.lower().startswith("api-key "):
        return auth_header[8:].strip()
    return ""


class IoTApiKeyAuthentication(BaseAuthentication):
    """
    Valida el hash SHA-256 de la API Key contra la colección equipos_refrigeracion
    en tiempo constante (hmac.compare_digest). Rechaza con HTTP 401 y registra en log de seguridad.
    """

    keyword = "Api-Key"

    def authenticate(self, request):
        django_request = getattr(request, "_request", request)
        client_ip = get_client_ip(django_request)
        raw_key = extract_api_key(django_request)

        if not raw_key:
            security_logger.warning(
                "Trama IoT rechazada (401 - falta X-API-Key): ip=%s path=%s",
                client_ip,
                django_request.path,
            )
            raise drf_exceptions.AuthenticationFailed("API Key requerida en cabecera X-API-Key.")

        from apps.monitoring.repositories import EquipoRepository

        key_digest = hash_api_key(raw_key)
        equipo = EquipoRepository().find_by_api_key_hash(key_digest)

        if not equipo or not verify_api_key(raw_key, equipo.get("api_key_hash", "")):
            security_logger.warning(
                "Trama IoT rechazada (401 - API Key inválida): ip=%s path=%s",
                client_ip,
                django_request.path,
            )
            raise drf_exceptions.AuthenticationFailed("API Key inválida o dispositivo no autorizado.")

        request.sensice_equipment = equipo
        return ({"type": "IOT_NODE", "codigo_equipo": equipo["codigo_equipo"]}, raw_key)

    def authenticate_header(self, request) -> str:
        return self.keyword


class IsValidIoTDevice(BasePermission):
    """Restringe el endpoint exclusivamente a nodos IoT autenticados por API Key."""

    message = "Acceso permitido solo para nodos IoT SensIce autorizados."

    def has_permission(self, request, view) -> bool:
        return getattr(request, "sensice_equipment", None) is not None
