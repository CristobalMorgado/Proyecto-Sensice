"""Rutas web del módulo de monitoreo en tiempo real y configuración de umbrales."""

from django.urls import path

from apps.monitoring import views

urlpatterns = [
    path("dashboard/", views.dashboard_view, name="dashboard"),
    path("umbrales/", views.umbrales_page_view, name="umbrales"),
]
