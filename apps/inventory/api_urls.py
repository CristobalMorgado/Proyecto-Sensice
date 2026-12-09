"""Rutas API REST del módulo de Mini-Inventario."""

from django.urls import path

from apps.inventory import views

urlpatterns = [
    path("insumos/", views.InsumoListCreateApiView.as_view(), name="api_insumos_list"),
    path(
        "insumos/<str:insumo_id>/",
        views.InsumoDetailApiView.as_view(),
        name="api_insumos_detail",
    ),
]
