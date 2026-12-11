"""Rutas web del módulo de Inventario de Medicamentos y Vacunas."""

from django.urls import path

from apps.inventory import views

urlpatterns = [
    path("inventario/", views.inventario_page_view, name="inventario"),
]
