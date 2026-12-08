"""
Utilidades criptográficas para contraseñas de usuarios y API Keys IoT.
Cumple OWASP A02 (Cryptographic Failures) y A07 (Authentication Failures).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from django.contrib.auth.hashers import check_password, make_password


def hash_password(raw_password: str) -> str:
    """Genera un hash criptográfico seguro (Argon2id / PBKDF2 vía Django)."""
    if not raw_password:
        raise ValueError("La contraseña no puede estar vacía.")
    return make_password(raw_password)


def verify_password(raw_password: str, stored_hash: str) -> bool:
    """Verifica una contraseña contra su hash en tiempo constante."""
    if not raw_password or not stored_hash:
        return False
    return check_password(raw_password, stored_hash)


def generate_api_key(prefix: str = "sensice_iot") -> str:
    """Genera una API Key de alta entropía (256 bits) para un nodo Arduino."""
    return f"{prefix}_{secrets.token_urlsafe(32)}"


def hash_api_key(raw_api_key: str) -> str:
    """Retorna el digest SHA-256 hexadecimal de una API Key para almacenar en BD."""
    return hashlib.sha256(raw_api_key.strip().encode("utf-8")).hexdigest()


def verify_api_key(raw_api_key: str, stored_hash: str) -> bool:
    """Compara el hash de la API Key en tiempo constante para evitar timing attacks."""
    if not raw_api_key or not stored_hash:
        return False
    computed = hash_api_key(raw_api_key)
    return hmac.compare_digest(computed, stored_hash)
