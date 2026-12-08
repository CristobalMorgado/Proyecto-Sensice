"""
Validadores y saneadores contra NoSQL Injection, CSV Formula Injection
y reglas de negocio críticas (OWASP A03).
"""

from __future__ import annotations

import re
from typing import Any

from core.exceptions import DomainValidationError

EMAIL_REGEX = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
CSV_DANGEROUS_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def assert_safe_mongo_payload(value: Any, _depth: int = 0) -> None:
    """
    Rechaza de forma recursiva claves con operadores MongoDB ('$ne', '$where', etc.),
    notación de punto maliciosa o bytes nulos antes de persistir datos (OWASP A03).
    """
    if _depth > 10:
        raise DomainValidationError("Estructura de datos demasiado profunda.")

    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise DomainValidationError("Clave de documento inválida.")
            if key.startswith("$") or "." in key or "\x00" in key:
                raise DomainValidationError("Caracteres no permitidos detectados en la entrada.")
            assert_safe_mongo_payload(item, _depth + 1)
    elif isinstance(value, list):
        for item in value:
            assert_safe_mongo_payload(item, _depth + 1)
    elif isinstance(value, str) and "\x00" in value:
        raise DomainValidationError("La entrada contiene caracteres nulos no permitidos.")


def sanitize_csv_cell(value: Any) -> str:
    """Neutraliza fórmulas peligrosas al exportar reportes CSV (CSV Injection)."""
    text = "" if value is None else str(value)
    text = text.replace("\r\n", " ").replace("\n", " ").strip()
    if text and text.startswith(CSV_DANGEROUS_PREFIXES):
        return f"'{text}"
    return text


def validate_email_format(email: str) -> str:
    """Normaliza y valida un correo electrónico."""
    normalized = (email or "").strip().lower()
    if not normalized or len(normalized) > 254 or not EMAIL_REGEX.match(normalized):
        raise DomainValidationError("Ingresa un correo electrónico válido.")
    return normalized


def validate_password_strength(password: str) -> None:
    """Exige política mínima segura de contraseñas (mínimo 8 caracteres, letras y números)."""
    if not password or len(password) < 8:
        raise DomainValidationError("La contraseña debe tener al menos 8 caracteres.")
    if not re.search(r"[A-Za-z]", password) or not re.search(r"\d", password):
        raise DomainValidationError("La contraseña debe incluir al menos una letra y un número.")


def validate_temperature_range(temp_min: float, temp_max: float) -> tuple[float, float]:
    """Valida que los umbrales térmicos sean numéricos, realistas y cumplan mín < máx (HU04)."""
    try:
        min_val = round(float(temp_min), 2)
        max_val = round(float(temp_max), 2)
    except (TypeError, ValueError) as exc:
        raise DomainValidationError("Las temperaturas deben ser valores numéricos válidos.") from exc

    if min_val < -50.0 or max_val > 80.0:
        raise DomainValidationError("El rango térmico debe estar dentro de -50 °C y 80 °C.")
    if min_val >= max_val:
        raise DomainValidationError(
            "La temperatura mínima debe ser estrictamente menor que la máxima."
        )
    return min_val, max_val
