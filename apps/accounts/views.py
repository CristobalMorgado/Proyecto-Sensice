"""Vistas web (MVT) y endpoints REST (DRF) para autenticación y gestión de cuentas."""

from __future__ import annotations

from django.contrib import messages
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.serializers import OperatorCreateSerializer, OperatorUpdateSerializer
from apps.accounts.services import (
    AuthService,
    OperatorService,
    PasswordResetService,
    TwoFactorService,
)
from core.exceptions import AuthenticationError, DomainValidationError
from core.security.permissions import (
    IsSensIceAdmin,
    IsSensIceAuthenticated,
    get_client_ip,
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
        auth_service = AuthService()
        two_factor_service = TwoFactorService()
        client_ip = get_client_ip(request)
        try:
            user = auth_service.authenticate(
                email=submitted_email,
                password=raw_password,
                client_ip=client_ip,
            )
            challenge_info = two_factor_service.issue_challenge(
                user_id=user["id"],
                enforce_cooldown=False,
                client_ip=client_ip,
            )
            # Pre-sesión restringida (NO autentica aún en el sistema — mitiga 2FA Bypass OWASP A07)
            safe_next = _safe_next_url(request, next_url)
            request.session.flush()
            request.session["sensice_2fa_user_id"] = user["id"]
            request.session["sensice_2fa_nonce"] = challenge_info["nonce"]
            request.session["sensice_2fa_next"] = safe_next
            return redirect("login_verify_2fa")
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


@require_http_methods(["GET", "POST"])
def login_verify_2fa_view(request: HttpRequest) -> HttpResponse:
    """Paso 2 del inicio de sesión: validación del código de 6 dígitos en menos de 1 minuto."""
    if resolve_authenticated_user(request):
        return redirect("dashboard")

    pending_user_id = request.session.get("sensice_2fa_user_id")
    pending_nonce = request.session.get("sensice_2fa_nonce")
    pending_next = request.session.get("sensice_2fa_next") or "/dashboard/"

    if not pending_user_id or not pending_nonce:
        return redirect("login")

    two_factor_service = TwoFactorService()
    error_message: str | None = None

    if request.method == "POST":
        raw_code = request.POST.get("otp_code") or ""
        try:
            public_user = two_factor_service.verify_challenge(
                user_id=pending_user_id,
                session_nonce=pending_nonce,
                raw_code=raw_code,
                client_ip=get_client_ip(request),
            )
            target_url = _safe_next_url(request, pending_next)
            AuthService.start_session(request, public_user)
            return redirect(target_url)
        except DomainValidationError as exc:
            error_message = exc.message
        except AuthenticationError as exc:
            request.session.flush()
            messages.error(request, exc.message)
            return redirect("login")

    ctx = two_factor_service.get_challenge_context(
        user_id=pending_user_id,
        session_nonce=pending_nonce,
    )
    if ctx is None:
        request.session.flush()
        return redirect("login")

    return render(
        request,
        "accounts/login_verify_2fa.html",
        {
            "page_title": "Verificación en Dos Pasos — SensIce",
            "masked_email": ctx["masked_email"],
            "remaining_seconds": ctx["remaining_seconds"],
            "error_message": error_message,
        },
    )


@require_http_methods(["GET", "POST"])
def login_resend_2fa_view(request: HttpRequest) -> HttpResponse:
    """Emite un nuevo código de 6 dígitos con temporizador fresco de 60s y enfriamiento anti-spam."""
    if resolve_authenticated_user(request):
        return redirect("dashboard")

    pending_user_id = request.session.get("sensice_2fa_user_id")
    if not pending_user_id:
        return redirect("login")

    if request.method == "GET":
        return redirect("login_verify_2fa")

    two_factor_service = TwoFactorService()
    try:
        info = two_factor_service.issue_challenge(
            user_id=pending_user_id,
            enforce_cooldown=True,
            client_ip=get_client_ip(request),
        )
        request.session["sensice_2fa_nonce"] = info["nonce"]
        messages.success(
            request,
            "Se envió un nuevo código de 6 dígitos a tu correo (válido por 60 segundos).",
        )
    except DomainValidationError as exc:
        messages.warning(request, exc.message)
    except AuthenticationError as exc:
        request.session.flush()
        messages.error(request, exc.message)
        return redirect("login")

    return redirect("login_verify_2fa")


@require_http_methods(["GET", "POST"])
def login_cancel_2fa_view(request: HttpRequest) -> HttpResponse:
    """Cancela la verificación pendiente, limpia el desafío OTP y regresa al login."""
    if request.method == "GET":
        if request.session.get("sensice_2fa_user_id"):
            return redirect("login_verify_2fa")
        return redirect("login")

    pending_user_id = request.session.get("sensice_2fa_user_id")
    if pending_user_id:
        TwoFactorService().user_repo.clear_2fa_challenge(pending_user_id)
    request.session.flush()
    return redirect("login")


@require_http_methods(["GET", "POST"])
def logout_view(request: HttpRequest) -> HttpResponse:
    """
    Cierre de sesión seguro mediante POST + CSRF.
    Si llega un GET (por ejemplo tras reactivación de cold-start en Render), nunca cierra
    la sesión en GET (anti Logout-CSRF) y muestra confirmación limpia sin caer en HTTP 405.
    """
    if request.method == "GET":
        if not resolve_authenticated_user(request):
            return redirect("login")
        return render(
            request,
            "accounts/logout_confirm.html",
            {"page_title": "Confirmar Cierre de Sesión — SensIce"},
        )

    AuthService.end_session(request, client_ip=get_client_ip(request))
    messages.success(request, "Has cerrado sesión correctamente.")
    return redirect("login")


@require_http_methods(["GET", "POST"])
def password_reset_request_view(request: HttpRequest) -> HttpResponse:
    """Solicita enlace temporal de recuperación por correo sin enumerar cuentas existentes."""
    if resolve_authenticated_user(request):
        return redirect("dashboard")

    submitted = False
    error_message: str | None = None

    if request.method == "POST":
        email = (request.POST.get("email") or "").strip()
        service = PasswordResetService()
        try:
            base_url = f"{request.scheme}://{request.get_host()}"
            service.request_reset(email=email, base_url=base_url)
            submitted = True
        except DomainValidationError as exc:
            error_message = exc.message

    return render(
        request,
        "accounts/password_reset_request.html",
        {
            "page_title": "Recuperar Contraseña — SensIce",
            "submitted": submitted,
            "error_message": error_message,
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


@require_role("ADMIN")
def operadores_page_view(request: HttpRequest) -> HttpResponse:
    """Módulo exclusivo ADMIN para gestionar cuentas de operadores."""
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
