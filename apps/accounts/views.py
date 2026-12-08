"""Vistas web (MVT) y endpoints REST (DRF) para autenticación y gestión de cuentas (HU01)."""

from __future__ import annotations

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.serializers import OperatorCreateSerializer, OperatorUpdateSerializer
from apps.accounts.services import AuthService, OperatorService, PasswordResetService
from core.exceptions import AuthenticationError, DomainValidationError
from core.security.permissions import (
    IsSensIceAdmin,
    IsSensIceAuthenticated,
    get_client_ip,
    require_auth,
    require_role,
    resolve_authenticated_user,
)


def _safe_next_url(request: HttpRequest, candidate: str | None) -> str:
    """Evita vulnerabilidades de Open Redirect validando que 'next' pertenezca al mismo host."""
    if candidate and url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return "/dashboard/"


def home_redirect_view(request: HttpRequest) -> HttpResponse:
    """Punto de entrada raíz: redirige al dashboard si hay sesión o al login si es anónimo."""
    if resolve_authenticated_user(request):
        return redirect("dashboard")
    return redirect("login")


@require_http_methods(["GET", "POST"])
def login_view(request: HttpRequest) -> HttpResponse:
    """Pantalla única de inicio de sesión con protección CSRF, Argon2id y rate-limit."""
    if resolve_authenticated_user(request):
        return redirect("dashboard")

    next_url = request.POST.get("next") or request.GET.get("next") or ""
    error_message: str | None = None
    submitted_email = ""

    if request.method == "POST":
        submitted_email = (request.POST.get("email") or "").strip().lower()
        raw_password = request.POST.get("password") or ""
        service = AuthService()
        try:
            user = service.authenticate(
                email=submitted_email,
                password=raw_password,
                client_ip=get_client_ip(request),
            )
            service.start_session(request, user)
            return redirect(_safe_next_url(request, next_url))
        except AuthenticationError as exc:
            error_message = exc.message

    return render(
        request,
        "accounts/login.html",
        {
            "page_title": "Iniciar Sesión — SensIce",
            "error_message": error_message,
            "submitted_email": submitted_email,
            "next_url": next_url,
        },
    )


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    """Cierre de sesión seguro estrictamente mediante POST + CSRF."""
    AuthService.end_session(request, client_ip=get_client_ip(request))
    messages.success(request, "Has cerrado sesión correctamente.")
    return redirect("login")


@require_http_methods(["GET", "POST"])
def password_reset_request_view(request: HttpRequest) -> HttpResponse:
    """Solicita enlace temporal de recuperación vía SMTP sin enumerar correos existentes."""
    if resolve_authenticated_user(request):
        return redirect("dashboard")

    submitted = False
    error_message: str | None = None
    dev_reset_url: str | None = None

    if request.method == "POST":
        email = (request.POST.get("email") or "").strip()
        service = PasswordResetService()
        try:
            base_url = f"{request.scheme}://{request.get_host()}"
            result = service.request_reset(email=email, base_url=base_url)
            submitted = True
            dev_reset_url = result.get("dev_reset_url")
        except DomainValidationError as exc:
            error_message = exc.message

    return render(
        request,
        "accounts/password_reset_request.html",
        {
            "page_title": "Recuperar Contraseña — SensIce",
            "submitted": submitted,
            "error_message": error_message,
            "dev_reset_url": dev_reset_url,
        },
    )


@require_http_methods(["GET", "POST"])
def password_reset_confirm_view(request: HttpRequest, token: str) -> HttpResponse:
    """Valida token temporal HMAC y permite definir una nueva contraseña segura."""
    service = PasswordResetService()
    token_valid = False
    token_error: str | None = None
    form_error: str | None = None

    try:
        service.verify_token(token)
        token_valid = True
    except DomainValidationError as exc:
        token_error = exc.message

    if request.method == "POST" and token_valid:
        new_password = request.POST.get("new_password") or ""
        confirm_password = request.POST.get("confirm_password") or ""
        try:
            service.confirm_reset(
                token=token,
                new_password=new_password,
                confirm_password=confirm_password,
            )
            messages.success(
                request,
                "Tu contraseña se actualizó correctamente. Ya puedes iniciar sesión.",
            )
            return redirect("login")
        except DomainValidationError as exc:
            form_error = exc.message

    return render(
        request,
        "accounts/password_reset_confirm.html",
        {
            "page_title": "Nueva Contraseña — SensIce",
            "token_valid": token_valid,
            "token_error": token_error,
            "form_error": form_error,
        },
    )


@require_auth
def dashboard_shell_view(request: HttpRequest) -> HttpResponse:
    """
    Vista autenticada inicial del Dashboard (Paso 3).
    En el Paso 5 se reemplazará por el monitor en tiempo real con Chart.js y alertas.
    """
    return render(
        request,
        "accounts/dashboard_placeholder.html",
        {
            "page_title": "Monitor en Vivo — SensIce",
            "active_nav": "monitor",
        },
    )


@require_role("ADMIN")
def operadores_page_view(request: HttpRequest) -> HttpResponse:
    """Módulo exclusivo ADMIN para gestionar cuentas de operadores (HU01 / RF02 / CU01)."""
    return render(
        request,
        "accounts/operadores.html",
        {
            "page_title": "Gestión de Operadores — SensIce",
            "active_nav": "operadores",
        },
    )


# ==============================================================================
# Endpoints REST (DRF + RBAC en Servidor)
# ==============================================================================


class CurrentUserApiView(APIView):
    permission_classes = [IsSensIceAuthenticated]

    def get(self, request: Request) -> Response:
        return Response({"user": request.sensice_user})


class OperatorListCreateApiView(APIView):
    permission_classes = [IsSensIceAdmin]

    def get(self, request: Request) -> Response:
        service = OperatorService()
        return Response({"operadores": service.list_accounts()})

    def post(self, request: Request) -> Response:
        serializer = OperatorCreateSerializer(data=request.data)
        if not serializer.is_valid():
            first_error = next(iter(serializer.errors.values()))[0]
            raise DomainValidationError(str(first_error))

        service = OperatorService()
        created = service.create_operator(
            nombre=serializer.validated_data["nombre"],
            email=serializer.validated_data["email"],
            password=serializer.validated_data["password"],
            actor_admin=request.sensice_user,
        )
        return Response({"operador": created}, status=status.HTTP_201_CREATED)


class OperatorDetailApiView(APIView):
    permission_classes = [IsSensIceAdmin]

    def patch(self, request: Request, user_id: str) -> Response:
        serializer = OperatorUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            first_error = next(iter(serializer.errors.values()))[0]
            raise DomainValidationError(str(first_error))

        service = OperatorService()
        updated = service.update_account(
            user_id,
            nombre=serializer.validated_data.get("nombre"),
            email=serializer.validated_data.get("email"),
            new_password=serializer.validated_data.get("new_password") or None,
            actor_admin=request.sensice_user,
        )
        return Response({"operador": updated})


class OperatorToggleStatusApiView(APIView):
    permission_classes = [IsSensIceAdmin]

    def post(self, request: Request, user_id: str) -> Response:
        service = OperatorService()
        updated = service.toggle_active_status(user_id, actor_admin=request.sensice_user)
        return Response({"operador": updated})
