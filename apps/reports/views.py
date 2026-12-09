"""Vistas web (MVT) y endpoints REST de solo lectura para Bitácora Histórica y Reportes (HU07)."""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.reports.services import AuditReportService
from core.security.permissions import IsSensIceAuthenticated, require_auth


@require_auth
def bitacora_page_view(request: HttpRequest) -> HttpResponse:
    """Vista de solo lectura de la bitácora inalterable accesible para ADMIN y OPERADOR."""
    return render(
        request,
        "reports/bitacora.html",
        {
            "page_title": "Bitácora y Reportes — SensIce",
            "active_nav": "bitacora",
        },
    )


def _extract_report_filters(request: Request) -> dict[str, str | None]:
    return {
        "desde": request.query_params.get("desde"),
        "hasta": request.query_params.get("hasta"),
        "hora_desde": request.query_params.get("hora_desde"),
        "hora_hasta": request.query_params.get("hora_hasta"),
        "event_filter": request.query_params.get("evento", "ALL"),
    }


class AuditLogListApiView(APIView):
    """
    Endpoint estrictamente de solo lectura (GET).
    Rechaza PUT/PATCH/DELETE con HTTP 405 Method Not Allowed (RNF03 / OWASP A01).
    """

    permission_classes = [IsSensIceAuthenticated]

    def get(self, request: Request) -> Response:
        service = AuditReportService()
        result = service.query_audit_log(**_extract_report_filters(request))
        return Response(result)


class ExportCsvApiView(APIView):
    """Descarga CSV con columnas separadas Fecha/Hora y saneamiento anti CSV Injection."""

    permission_classes = [IsSensIceAuthenticated]

    def get(self, request: Request) -> HttpResponse:
        service = AuditReportService()
        csv_bytes, filename = service.export_csv(
            **_extract_report_filters(request),
            actor_user=request.sensice_user,
        )
        response = HttpResponse(csv_bytes, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response


class ExportPdfApiView(APIView):
    """Descarga PDF técnico generado en servidor con ReportLab respetando todos los filtros."""

    permission_classes = [IsSensIceAuthenticated]

    def get(self, request: Request) -> HttpResponse:
        service = AuditReportService()
        pdf_bytes, filename = service.export_pdf(
            **_extract_report_filters(request),
            actor_user=request.sensice_user,
        )
        response = HttpResponse(pdf_bytes, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}"'
        return response
