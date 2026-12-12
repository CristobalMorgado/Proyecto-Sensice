"""Vistas web (MVT) y endpoints REST (DRF) para monitoreo en vivo, ingesta IoT y umbrales."""

from __future__ import annotations

import logging

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.monitoring.serializers import (
    ConnectivitySettingsSerializer,
    IncidentAttendSerializer,
    TelemetryIngestSerializer,
    ThresholdUpdateSerializer,
)
from apps.monitoring.services import (
    DEFAULT_TELEMETRY_INTERVAL_SECONDS,
    ConnectivityWatchdogService,
    MonitorDashboardService,
    TelemetryAndAlertService,
    ThresholdService,
)
from core.exceptions import DomainValidationError
from core.security.iot_auth import IoTApiKeyAuthentication, IsValidIoTDevice
from core.security.permissions import (
    IsSensIceAdmin,
    IsSensIceAuthenticated,
    get_client_ip,
    require_auth,
    require_role,
)

security_logger = logging.getLogger("sensice.security")


# ==============================================================================
# Vistas Web MVT (Responsivas con RBAC en Servidor)
# ==============================================================================


@require_auth
def dashboard_view(request: HttpRequest) -> HttpResponse:
    """Dashboard principal de monitoreo térmico en tiempo real."""
    return render(
        request,
        "monitoring/dashboard.html",
        {
            "page_title": "Monitor en Vivo — SensIce",
            "active_nav": "monitor",
        },
    )


@require_role("ADMIN")
def umbrales_page_view(request: HttpRequest) -> HttpResponse:
    """Módulo exclusivo ADMIN para configurar y auditar umbrales térmicos."""
    return render(
        request,
        "monitoring/umbrales.html",
        {
            "page_title": "Configuración de Umbrales — SensIce",
            "active_nav": "umbrales",
        },
    )


# ==============================================================================
# Endpoints REST (DRF)
# ==============================================================================


class TelemetryIngestApiView(APIView):
    """
    Endpoint oficial de ingesta para el nodo Arduino UNO R4 WiFi.
    Autenticado exclusivamente mediante X-API-Key hasheada (sin sesión ni CSRF de navegador).
    """

    authentication_classes = [IoTApiKeyAuthentication]
    permission_classes = [IsValidIoTDevice]

    def post(self, request: Request) -> Response:
        serializer = TelemetryIngestSerializer(data=request.data)
        if not serializer.is_valid():
            django_req = getattr(request, "_request", request)
            security_logger.warning(
                "Trama IoT malformada (400) desde ip=%s equipo=%s errores=%s",
                get_client_ip(django_req),
                request.sensice_equipment.get("codigo_equipo"),
                serializer.errors,
            )
            first_err = next(iter(serializer.errors.values()))[0]
            raise DomainValidationError(f"Trama JSON inválida: {first_err}")

        validated = serializer.validated_data
        service = TelemetryAndAlertService()
        result = service.ingest_reading(
            equipo=request.sensice_equipment,
            temperatura=validated["temperatura"],
            estado_energia=validated["estado_energia"],
            reported_equipment_code=validated.get("codigo_equipo"),
            dispatch_async=True,
        )
        return Response(result["data"], status=result["http_status"])


class DeviceConfigApiView(APIView):
    """
    Endpoint liviano para que el nodo Arduino UNO R4 WiFi consulte su frecuencia de envío
    configurada por el ADMIN (autenticado mediante X-API-Key).
    """

    authentication_classes = [IoTApiKeyAuthentication]
    permission_classes = [IsValidIoTDevice]

    def get(self, request: Request) -> Response:
        equipo = request.sensice_equipment
        con = equipo.get("conectividad") or {}
        intervalo = int(
            con.get("intervalo_envio_segundos", DEFAULT_TELEMETRY_INTERVAL_SECONDS)
        )
        return Response(
            {
                "codigo_equipo": equipo["codigo_equipo"],
                "intervalo_envio_segundos": intervalo,
                "modo_mantenimiento": bool(con.get("modo_mantenimiento", False)),
            }
        )


class LiveMonitorApiView(APIView):
    """Snapshot ligero JSON para refrescar dashboard y gráfico Chart.js en < 2 s."""

    permission_classes = [IsSensIceAuthenticated]

    def get(self, request: Request) -> Response:
        window = (request.query_params.get("window") or "recent").strip().lower()
        service = MonitorDashboardService()
        snapshot = service.get_live_snapshot(window=window)
        return Response(snapshot)


class ActiveIncidentsApiView(APIView):
    """Lista los incidentes críticos en estado ACTIVO para el equipo monitoreado."""

    permission_classes = [IsSensIceAuthenticated]

    def get(self, request: Request) -> Response:
        service = TelemetryAndAlertService()
        return Response({"incidentes": service.list_active_incidents()})


class AttendIncidentApiView(APIView):
    """Permite a ADMIN u OPERADOR confirmar atención de un incidente (ACTIVO -> ATENDIDO)."""

    permission_classes = [IsSensIceAuthenticated]

    def post(self, request: Request, incidente_id: str) -> Response:
        serializer = IncidentAttendSerializer(data=request.data)
        if not serializer.is_valid():
            first_err = next(iter(serializer.errors.values()))[0]
            raise DomainValidationError(str(first_err))

        service = TelemetryAndAlertService()
        updated = service.attend_incident(
            incidente_id,
            actor_user=request.sensice_user,
            nota_atencion=serializer.validated_data.get("nota_atencion", ""),
        )
        return Response({"incidente": updated})


class ThresholdsApiView(APIView):
    """Consulta de umbrales (cualquier rol autenticado) y modificación exclusiva ADMIN."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsSensIceAuthenticated()]
        return [IsSensIceAdmin()]

    def get(self, request: Request) -> Response:
        service = ThresholdService()
        return Response({"equipo": service.get_thresholds()})

    def put(self, request: Request) -> Response:
        serializer = ThresholdUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            first_err = next(iter(serializer.errors.values()))[0]
            raise DomainValidationError(str(first_err))

        service = ThresholdService()
        updated = service.update_thresholds(
            temp_min=serializer.validated_data["temp_min"],
            temp_max=serializer.validated_data["temp_max"],
            actor_admin=request.sensice_user,
        )
        return Response({"equipo": updated})


class ConnectivitySettingsApiView(APIView):
    """Consulta de conectividad/watchdog (autenticados) y ajuste exclusivo ADMIN."""

    def get_permissions(self):
        if self.request.method == "GET":
            return [IsSensIceAuthenticated()]
        return [IsSensIceAdmin()]

    def get(self, request: Request) -> Response:
        service = ConnectivityWatchdogService()
        equipo = service.equipo_repo.get_required_by_code()
        return Response({"conectividad": service.evaluate_equipment(equipo, dispatch_async=True)})

    def put(self, request: Request) -> Response:
        serializer = ConnectivitySettingsSerializer(data=request.data)
        if not serializer.is_valid():
            first_err = next(iter(serializer.errors.values()))[0]
            raise DomainValidationError(str(first_err))

        service = ConnectivityWatchdogService()
        updated = service.update_settings(
            actor_admin=request.sensice_user,
            timeout_segundos=serializer.validated_data.get("timeout_segundos"),
            intervalo_envio_segundos=serializer.validated_data.get("intervalo_envio_segundos"),
            modo_mantenimiento=serializer.validated_data.get("modo_mantenimiento"),
        )
        return Response({"conectividad": updated})


class ConnectivityAckApiView(APIView):
    """Permite a ADMIN u OPERADOR confirmar visualmente el aviso de pérdida de señal."""

    permission_classes = [IsSensIceAuthenticated]

    def post(self, request: Request) -> Response:
        service = ConnectivityWatchdogService()
        updated = service.acknowledge_offline(actor_user=request.sensice_user)
        return Response({"conectividad": updated})
