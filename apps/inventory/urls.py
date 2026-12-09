"""Rutas web del módulo de Mini-Inventario."""

from django.urls import path

from apps.inventory import views

urlpatterns = [
    path("inventario/", views.inventario_page_view, name="inventario"),
]
