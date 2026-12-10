"""Rutas web del módulo de autenticación y cuentas."""

from django.urls import path

from apps.accounts import views

urlpatterns = [
    path("", views.home_redirect_view, name="home"),
    path("login/", views.login_view, name="login"),
    path("login/verificar-codigo/", views.login_verify_2fa_view, name="login_verify_2fa"),
    path("login/reenviar-codigo/", views.login_resend_2fa_view, name="login_resend_2fa"),
    path("login/cancelar-codigo/", views.login_cancel_2fa_view, name="login_cancel_2fa"),
    path("logout/", views.logout_view, name="logout"),
    path("recuperar-clave/", views.password_reset_request_view, name="password_reset_request"),
    path(
        "recuperar-clave/<str:token>/",
        views.password_reset_confirm_view,
        name="password_reset_confirm",
    ),
    path("operadores/", views.operadores_page_view, name="operadores"),
]
