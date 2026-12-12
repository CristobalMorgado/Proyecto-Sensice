"""Serializadores DRF estrictos para ingesta IoT, incidentes y umbrales térmicos."""

from __future__ import annotations

import math
from typing import Any

from rest_framework import serializers


class TelemetryIngestSerializer(serializers.Serializer):
    """
    Valida la trama JSON enviada por el nodo Arduino UNO R4 WiFi.
    Soporta estado_energia ('NORMAL' | 'CORTE_220V') y el alias booleano energia_220v.
    """

    temperatura = serializers.FloatField(min_value=-50.0, max_value=80.0)
    estado_energia = serializers.ChoiceField(
        choices=["NORMAL", "CORTE_220V"],
        required=False,
    )
    energia_220v = serializers.BooleanField(required=False)
    codigo_equipo = serializers.CharField(
        max_length=64, required=False, allow_blank=False, trim_whitespace=True
    )

    def validate_temperatura(self, value: float) -> float:
        if math.isnan(value) or math.isinf(value):
            raise serializers.ValidationError("La temperatura debe ser un número finito válido.")
        return round(float(value), 2)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        estado = attrs.get("estado_energia")
        energia_bool = attrs.get("energia_220v")

        if estado is None and energia_bool is None:
            raise serializers.ValidationError(
                "Debes indicar 'estado_energia' ('NORMAL' o 'CORTE_220V') o 'energia_220v' (true/false)."
            )

        if estado is None:
            attrs["estado_energia"] = "NORMAL" if energia_bool else "CORTE_220V"
        elif energia_bool is not None:
            expected = "NORMAL" if energia_bool else "CORTE_220V"
            if estado != expected:
                raise serializers.ValidationError(
                    "Inconsistencia entre 'estado_energia' y 'energia_220v'."
                )

        return attrs


class IncidentAttendSerializer(serializers.Serializer):
    nota_atencion = serializers.CharField(
        max_length=300, required=False, allow_blank=True, trim_whitespace=True
    )


class ThresholdUpdateSerializer(serializers.Serializer):
    """Valida la actualización de límites térmicos por el ADMIN."""

    temp_min = serializers.FloatField(min_value=-50.0, max_value=80.0)
    temp_max = serializers.FloatField(min_value=-50.0, max_value=80.0)

    def validate_temp_min(self, value: float) -> float:
        if math.isnan(value) or math.isinf(value):
            raise serializers.ValidationError("La temperatura mínima debe ser un número válido.")
        return round(float(value), 2)

    def validate_temp_max(self, value: float) -> float:
        if math.isnan(value) or math.isinf(value):
            raise serializers.ValidationError("La temperatura máxima debe ser un número válido.")
        return round(float(value), 2)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if attrs["temp_min"] >= attrs["temp_max"]:
            raise serializers.ValidationError(
                "La temperatura mínima debe ser estrictamente menor que la máxima."
            )
        return attrs


class ConnectivitySettingsSerializer(serializers.Serializer):
    """Valida configuración del Watchdog Sin Señal, frecuencia de envío IoT y Modo Mantenimiento (exclusivo ADMIN)."""

    timeout_segundos = serializers.IntegerField(min_value=30, max_value=3600, required=False)
    intervalo_envio_segundos = serializers.IntegerField(min_value=5, max_value=1800, required=False)
    modo_mantenimiento = serializers.BooleanField(required=False)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if (
            "timeout_segundos" not in attrs
            and "intervalo_envio_segundos" not in attrs
            and "modo_mantenimiento" not in attrs
        ):
            raise serializers.ValidationError(
                "Debes indicar 'timeout_segundos', 'intervalo_envio_segundos' o 'modo_mantenimiento'."
            )
        return attrs
