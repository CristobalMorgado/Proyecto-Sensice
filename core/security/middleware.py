"""
Middleware de cabeceras de seguridad HTTP (OWASP A05 / A03).
Aplica Content-Security-Policy estricta sin scripts ni estilos inline.
"""

from __future__ import annotations

from typing import Callable

from django.http import HttpRequest, HttpResponse


class SecurityHeadersMiddleware:
    """Inyecta cabeceras defensivas en todas las respuestas de SensIce."""

    CSP_POLICY = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        "connect-src 'self'; "
        "object-src 'none'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)

        response.setdefault("Content-Security-Policy", self.CSP_POLICY)
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.setdefault("Cross-Origin-Opener-Policy", "same-origin")

        if (
            request.path.startswith("/api/")
            or request.path.startswith("/login/")
            or request.path.startswith("/logout/")
            or request.session.get("sensice_user_id")
            or request.session.get("sensice_2fa_user_id")
        ):
            response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            response["Pragma"] = "no-cache"

        return response
