"""Rutas web del módulo de Bitácora Histórica y Reportes."""

from django.urls import path

from apps.reports import views

urlpatterns = [
    path("bitacora/", views.bitacora_page_view, name="bitacora"),
]
