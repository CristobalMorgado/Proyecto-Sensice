"""Enrutamiento raíz modular de SensIce."""

from django.urls import include, path

from core.views import health_api_view, system_status_view

urlpatterns = [
    path("", include("apps.accounts.urls")),
    path("", include("apps.monitoring.urls")),
    path("", include("apps.inventory.urls")),
    path("", include("apps.reports.urls")),
    path("sistema/", system_status_view, name="system_status"),
    path("api/v1/health/", health_api_view, name="api_health"),
    path("api/v1/", include("apps.accounts.api_urls")),
    path("api/v1/", include("apps.monitoring.api_urls")),
    path("api/v1/", include("apps.inventory.api_urls")),
    path("api/v1/", include("apps.reports.api_urls")),
]
