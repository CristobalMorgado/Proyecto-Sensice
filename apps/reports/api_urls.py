"""Rutas API REST de solo lectura del módulo de Bitácora y Reportes (HU07)."""

from django.urls import path

from apps.reports import views

urlpatterns = [
    path("bitacora/", views.AuditLogListApiView.as_view(), name="api_bitacora_list"),
    path("bitacora/export/csv/", views.ExportCsvApiView.as_view(), name="api_bitacora_csv"),
    path("bitacora/export/pdf/", views.ExportPdfApiView.as_view(), name="api_bitacora_pdf"),
]
