"""
Limitador de intentos fallidos de inicio de sesión (anti fuerza bruta — OWASP A07).
Thread-safe y configurable desde settings.SENSICE.
"""

from __future__ import annotations

import threading
import time

from django.conf import settings


class LoginRateLimiter:
    """Bloquea temporalmente combinaciones (IP, email) tras exceder intentos fallidos."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._attempts: dict[str, list[float]] = {}
        self._locked_until: dict[str, float] = {}

    @staticmethod
    def _make_key(client_ip: str, email: str) -> str:
        return f"{(client_ip or 'unknown').strip()}::{(email or '').strip().lower()}"

    def is_blocked(self, client_ip: str, email: str) -> tuple[bool, int]:
        """Retorna (bloqueado, segundos_restantes)."""
        key = self._make_key(client_ip, email)
        now = time.monotonic()
        with self._lock:
            unlock_at = self._locked_until.get(key)
            if unlock_at is None:
                return False, 0
            if now >= unlock_at:
                self._locked_until.pop(key, None)
                self._attempts.pop(key, None)
                return False, 0
            return True, max(1, int(unlock_at - now))

    def record_failure(self, client_ip: str, email: str) -> tuple[bool, int]:
        """Registra un fallo y activa bloqueo si se alcanzó el máximo permitido."""
        max_attempts = settings.SENSICE.get("LOGIN_MAX_ATTEMPTS", 5)
        lockout_seconds = settings.SENSICE.get("LOGIN_LOCKOUT_SECONDS", 300)
        key = self._make_key(client_ip, email)
        now = time.monotonic()

        with self._lock:
            window_start = now - lockout_seconds
            recent = [ts for ts in self._attempts.get(key, []) if ts >= window_start]
            recent.append(now)
            self._attempts[key] = recent

            if len(recent) >= max_attempts:
                self._locked_until[key] = now + lockout_seconds
                return True, lockout_seconds
            return False, 0

    def reset(self, client_ip: str, email: str) -> None:
        key = self._make_key(client_ip, email)
        with self._lock:
            self._attempts.pop(key, None)
            self._locked_until.pop(key, None)

    def clear_all(self) -> None:
        """Limpia todo el estado (útil en pruebas automatizadas)."""
        with self._lock:
            self._attempts.clear()
            self._locked_until.clear()


login_rate_limiter = LoginRateLimiter()
