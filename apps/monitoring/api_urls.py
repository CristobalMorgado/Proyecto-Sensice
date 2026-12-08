"""Rutas API REST del módulo de monitoreo, telemetría IoT e incidentes."""

from django.urls import path

from apps.monitoring import views

urlpatterns = [
    path("lecturas/", views.TelemetryIngestApiView.as_view(), name="api_iot_ingest"),
    path("monitor/incidents/", views.ActiveIncidentsApiView.as_view(), name="api_monitor_incidents"),
    path(
        "monitor/incidents/<str:incidente_id>/attend/",
        views.AttendIncidentApiView.as_view(),
        name="api_monitor_incident_attend",
    ),
]
