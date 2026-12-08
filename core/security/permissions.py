"""
Control de acceso basado en roles (RBAC) en servidor para vistas Django MVT y API DRF.
Cumple OWASP A01 (Broken Access Control), A07 y RNF11:
- Revalida cuenta activa y session_version directamente contra MongoDB en cada solicitud.
- Nunca depende únicamente de ocultar elementos en el frontend.
"""

from __future__ import annotations

import logging
from functools import wraps
from typing import Any, Callable
from urllib.parse import urlencode

from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import CsrfViewMiddleware
from django.shortcuts import redirect, render
from rest_framework import exceptions as drf_exceptions
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import BasePermission

from core.exceptions import DatabaseUnavailableError

security_logger = logging.getLogger("sensice.security")


def get_client_ip(request: HttpRequest) -> str:
    """Obtiene la IP del cliente respetando X-Forwarded-For detrás de proxy inverso."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "127.0.0.1")


def serialize_public_user(user_doc: dict[str, Any]) -> dict[str, Any]:
    """Construye una representación segura del usuario (nunca incluye password_hash)."""
    return {
        "id": str(user_doc["_id"]),
        "nombre": user_doc["nombre"],
        "email": user_doc["email"],
        "rol": user_doc["rol"],
        "activo": bool(user_doc["activo"]),
        "session_version": int(user_doc.get("session_version", 1)),
    }


def resolve_authenticated_user(
    request: HttpRequest,
    user_repo=None,
) -> dict[str, Any] | None:
    """
    Valida la sesión actual contra la colección usuarios en MongoDB.
    Si la cuenta fue desactivada o cambió su contraseña, destruye la sesión de inmediato.
    """
    if hasattr(request, "_sensice_user_resolved"):
        return getattr(request, "sensice_user", None)

    user_id = request.session.get("sensice_user_id")
    token_version = request.session.get("sensice_session_version")

    if not user_id:
        request.sensice_user = None
        request._sensice_user_resolved = True
        return None

    if user_repo is None:
        from apps.accounts.repositories import UsuarioRepository

        repo = UsuarioRepository()
    else:
        repo = user_repo
    try:
        user_doc = repo.find_by_id(user_id)
    except (DatabaseUnavailableError, Exception):
        request.sensice_user = None
        request._sensice_user_resolved = True
        return None

    if not user_doc or not user_doc.get("activo", False):
        security_logger.info("Sesión invalidada: cuenta inexistente o desactivada (%s).", user_id)
        request.session.flush()
        request.sensice_user = None
        request._sensice_user_resolved = True
        return None

    current_version = int(user_doc.get("session_version", 1))
    if token_version != current_version:
        security_logger.info("Sesión invalidada por cambio de credenciales/estado (%s).", user_id)
        request.session.flush()
        request.sensice_user = None
        request._sensice_user_resolved = True
        return None

    public_user = serialize_public_user(user_doc)
    request.sensice_user = public_user
    request._sensice_user_resolved = True
    return public_user


class SensIceSessionUserMiddleware:
    """Inyecta request.sensice_user en cada petición autenticada."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        resolve_authenticated_user(request)
        return self.get_response(request)


def require_auth(view_func: Callable) -> Callable:
    """Decorador MVT que exige sesión autenticada válida."""

    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        user = resolve_authenticated_user(request)
        if not user:
            next_param = urlencode({"next": request.get_full_path()})
            return redirect(f"/login/?{next_param}")
        return view_func(request, *args, **kwargs)

    return _wrapped


def require_role(*allowed_roles: str) -> Callable:
    """Decorador MVT que exige sesión autenticada y pertenencia a los roles permitidos."""

    allowed = {role.upper() for role in allowed_roles}

    def decorator(view_func: Callable) -> Callable:
        @wraps(view_func)
        def _wrapped(request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
            user = resolve_authenticated_user(request)
            if not user:
                next_param = urlencode({"next": request.get_full_path()})
                return redirect(f"/login/?{next_param}")

            if user["rol"].upper() not in allowed:
                security_logger.warning(
                    "RBAC bloqueó acceso de %s (%s) a %s",
                    user["email"],
                    user["rol"],
                    request.path,
                )
                return render(
                    request,
                    "core/403.html",
                    {"page_title": "Acceso Restringido — SensIce"},
                    status=403,
                )
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator


class _CsrfEnforcer(CsrfViewMiddleware):
    def _reject(self, request, reason):
        return reason


class SensIceSessionAuthentication(BaseAuthentication):
    """
    Autenticación DRF basada en sesión firmada SensIce + revalidación viva en MongoDB
    con verificación obligatoria de CSRF en métodos modificadores (OWASP A07).
    """

    def authenticate(self, request):
        django_request = getattr(request, "_request", request)
        user = resolve_authenticated_user(django_request)
        if not user:
            return None

        if django_request.method not in ("GET", "HEAD", "OPTIONS", "TRACE"):
            check = _CsrfEnforcer(lambda req: HttpResponse())
            check.process_request(django_request)
            reason = check.process_view(django_request, None, (), {})
            if reason:
                security_logger.warning("CSRF rechazado en API %s: %s", django_request.path, reason)
                raise drf_exceptions.PermissionDenied(f"Validación CSRF fallida: {reason}")

        request.sensice_user = user
        return (user, None)


class IsSensIceAuthenticated(BasePermission):
    """Permiso DRF base: exige sesión web válida verificada en MongoDB."""

    message = "Debes iniciar sesión para acceder a este recurso."

    def has_permission(self, request, view) -> bool:
        django_request = getattr(request, "_request", request)
        user = resolve_authenticated_user(django_request)
        request.sensice_user = user
        return user is not None


class IsSensIceAdmin(IsSensIceAuthenticated):
    """Permiso DRF heredado: restringe el endpoint exclusivamente al rol ADMIN."""

    message = "Acceso denegado: esta acción es exclusiva para el rol ADMIN."

    def has_permission(self, request, view) -> bool:
        if not super().has_permission(request, view):
            return False
        user = getattr(request, "sensice_user", None)
        is_admin = bool(user and user.get("rol") == "ADMIN")
        if not is_admin:
            security_logger.warning(
                "RBAC API bloqueó acceso de %s (%s) a %s",
                user.get("email") if user else "anon",
                user.get("rol") if user else "none",
                request.path,
            )
        return is_admin
