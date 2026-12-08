"""Serializadores DRF con validación estricta de tipos para gestión de operadores."""

from rest_framework import serializers


class OperatorCreateSerializer(serializers.Serializer):
    nombre = serializers.CharField(min_length=2, max_length=120, trim_whitespace=True)
    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(min_length=8, max_length=128, write_only=True)


class OperatorUpdateSerializer(serializers.Serializer):
    nombre = serializers.CharField(
        min_length=2, max_length=120, trim_whitespace=True, required=False
    )
    email = serializers.EmailField(max_length=254, required=False)
    new_password = serializers.CharField(
        min_length=8, max_length=128, write_only=True, required=False, allow_blank=True
    )
