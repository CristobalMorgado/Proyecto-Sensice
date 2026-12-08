"""Endpoints API REST para ingesta de telemetría IoT y gestión de incidentes críticos."""

from __future__ import annotations

import logging

from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.monitoring.serializers import IncidentAttendSerializer, TelemetryIngestSerializer
from apps.monitoring.services import TelemetryAndAlertService
from core.exceptions import DomainValidationError
from core.security.iot_auth import IoTApiKeyAuthentication, IsValidIoTDevice
from core.security.permissions import IsSensIceAuthenticated, get_client_ip

security_logger = logging.getLogger("sensice.security")


class TelemetryIngestApiView(APIView):
    """
    Endpoint oficial de ingesta para Arduino UNO R4 WiFi (HU08 / HU05 / HU06 / DS01).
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
