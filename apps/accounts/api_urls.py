"""Rutas API REST del módulo de autenticación y cuentas."""

from django.urls import path

from apps.accounts import views

urlpatterns = [
    path("auth/me/", views.CurrentUserApiView.as_view(), name="api_auth_me"),
    path("operadores/", views.OperatorListCreateApiView.as_view(), name="api_operadores_list"),
    path(
        "operadores/<str:user_id>/",
        views.OperatorDetailApiView.as_view(),
        name="api_operadores_detail",
    ),
    path(
        "operadores/<str:user_id>/toggle-status/",
        views.OperatorToggleStatusApiView.as_view(),
        name="api_operadores_toggle",
    ),
]
