"""Vistas web (MVT) y endpoints REST (DRF) del Mini-Inventario de Insumos (HU03 / RF05)."""

from __future__ import annotations

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.inventory.serializers import InsumoCreateSerializer, InsumoUpdateSerializer
from apps.inventory.services import InventoryService
from core.exceptions import DomainValidationError
from core.security.permissions import IsSensIceAuthenticated, require_auth


@require_auth
def inventario_page_view(request: HttpRequest) -> HttpResponse:
    """Vista responsiva del mini-inventario accesible para ADMIN y OPERADOR (HU03)."""
    return render(
        request,
        "inventory/inventario.html",
        {
            "page_title": "Inventario de Medicamentos y Vacunas — SensIce",
            "active_nav": "inventario",
        },
    )


class InsumoListCreateApiView(APIView):
    """Lista insumos activos/todos y registra nuevos medicamentos o vacunas."""

    permission_classes = [IsSensIceAuthenticated]

    def get(self, request: Request) -> Response:
        include_inactive = (
            request.query_params.get("include_inactive", "").strip().lower() in {"1", "true", "yes"}
        )
        service = InventoryService()
        return Response(service.list_inventory(include_inactive=include_inactive))

    def post(self, request: Request) -> Response:
        serializer = InsumoCreateSerializer(data=request.data)
        if not serializer.is_valid():
            first_error = next(iter(serializer.errors.values()))[0]
            raise DomainValidationError(str(first_error))

        data = serializer.validated_data
        service = InventoryService()
        created = service.create_insumo(
            nombre=data["nombre"],
            lote=data.get("lote", ""),
            temp_min=data["temp_min"],
            temp_max=data["temp_max"],
            stock=data["stock"],
            precio_unitario=data["precio_unitario"],
            fecha_vencimiento=data["fecha_vencimiento"],
            actor_user=request.sensice_user,
        )
        return Response({"insumo": created}, status=status.HTTP_201_CREATED)


class InsumoDetailApiView(APIView):
    """Actualiza datos/stock de un insumo o aplica baja lógica (DELETE -> activo=False)."""

    permission_classes = [IsSensIceAuthenticated]

    def put(self, request: Request, insumo_id: str) -> Response:
        serializer = InsumoUpdateSerializer(data=request.data)
        if not serializer.is_valid():
            first_error = next(iter(serializer.errors.values()))[0]
            raise DomainValidationError(str(first_error))

        data = serializer.validated_data
        service = InventoryService()
        updated = service.update_insumo(
            insumo_id,
            nombre=data["nombre"],
            lote=data.get("lote", ""),
            temp_min=data["temp_min"],
            temp_max=data["temp_max"],
            stock=data["stock"],
            precio_unitario=data["precio_unitario"],
            fecha_vencimiento=data["fecha_vencimiento"],
            actor_user=request.sensice_user,
        )
        return Response({"insumo": updated})

    def delete(self, request: Request, insumo_id: str) -> Response:
        service = InventoryService()
        deactivated = service.dar_de_baja_insumo(insumo_id, actor_user=request.sensice_user)
        return Response({"insumo": deactivated})
