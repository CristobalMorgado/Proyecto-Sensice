"""Serializadores DRF estrictos para Mini-Inventario de Insumos Termosensibles (HU03 / CU03)."""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from rest_framework import serializers

CHILE_TZ = ZoneInfo("America/Santiago")


def _today_chile() -> date:
    return datetime.now(CHILE_TZ).date()


class BaseInsumoSerializer(serializers.Serializer):
    """Reglas compartidas heredables para creación y actualización de insumos."""

    nombre = serializers.CharField(min_length=2, max_length=150, trim_whitespace=True)
    lote = serializers.CharField(
        max_length=80, required=False, allow_blank=True, default="", trim_whitespace=True
    )
    temp_min = serializers.FloatField(min_value=-50.0, max_value=80.0)
    temp_max = serializers.FloatField(min_value=-50.0, max_value=80.0)
    precio_unitario = serializers.IntegerField(min_value=0, max_value=100_000_000)
    fecha_vencimiento = serializers.DateField(format="%Y-%m-%d", input_formats=["%Y-%m-%d"])

    def validate_temp_min(self, value: float) -> float:
        if math.isnan(value) or math.isinf(value):
            raise serializers.ValidationError("Temperatura mínima inválida.")
        return round(float(value), 2)

    def validate_temp_max(self, value: float) -> float:
        if math.isnan(value) or math.isinf(value):
            raise serializers.ValidationError("Temperatura máxima inválida.")
        return round(float(value), 2)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["temp_min"] >= attrs["temp_max"]:
            raise serializers.ValidationError(
                "La temperatura mínima del insumo debe ser estrictamente menor que la máxima."
            )
        return attrs


class InsumoCreateSerializer(BaseInsumoSerializer):
    """Alta de insumo: exige stock > 0 y fecha de vencimiento vigente (CU03 Exc. 1)."""

    stock = serializers.IntegerField(min_value=1, max_value=1_000_000)

    def validate_fecha_vencimiento(self, value: date) -> date:
        if value < _today_chile():
            raise serializers.ValidationError(
                "No se puede registrar un insumo con fecha de vencimiento expirada."
            )
        return value


class InsumoUpdateSerializer(BaseInsumoSerializer):
    """Actualización de insumo: permite stock >= 0 (para reflejar consumo total antes de baja)."""

    stock = serializers.IntegerField(min_value=0, max_value=1_000_000)
