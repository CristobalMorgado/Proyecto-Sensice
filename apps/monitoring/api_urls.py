"""Rutas API REST del módulo de monitoreo, telemetría IoT, umbrales e incidentes."""

from django.urls import path

from apps.monitoring import views

urlpatterns = [
    path("lecturas/", views.TelemetryIngestApiView.as_view(), name="api_iot_ingest"),
    path("lecturas/config/", views.DeviceConfigApiView.as_view(), name="api_iot_config"),
    path("monitor/live/", views.LiveMonitorApiView.as_view(), name="api_monitor_live"),
    path(
        "monitor/connectivity/",
        views.ConnectivitySettingsApiView.as_view(),
        name="api_monitor_connectivity",
    ),
    path(
        "monitor/connectivity/ack/",
        views.ConnectivityAckApiView.as_view(),
        name="api_monitor_connectivity_ack",
    ),
    path("monitor/incidents/", views.ActiveIncidentsApiView.as_view(), name="api_monitor_incidents"),
    path(
        "monitor/incidents/<str:incidente_id>/attend/",
        views.AttendIncidentApiView.as_view(),
        name="api_monitor_incident_attend",
    ),
    path("umbrales/", views.ThresholdsApiView.as_view(), name="api_umbrales"),
]
