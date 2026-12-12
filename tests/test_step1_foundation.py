"""Pruebas de verificación del Paso 1: fundación segura, cabeceras OWASP, hashing y repositorios."""

from django.test import Client, SimpleTestCase

from core.db.base_repository import AppendOnlyRepository
from core.exceptions import DomainValidationError, ImmutabilityViolationError
from core.security.hashing import (
    generate_api_key,
    hash_api_key,
    hash_password,
    verify_api_key,
    verify_password,
)
from core.security.validators import (
    assert_safe_mongo_payload,
    sanitize_csv_cell,
    validate_temperature_range,
)


class _DummyAppendOnlyRepo(AppendOnlyRepository):
    collection_name = "lecturas_termicas"


class Step1FoundationTests(SimpleTestCase):
    """Valida controles OWASP base, rutas de diagnóstico e inalterabilidad."""

    def setUp(self) -> None:
        self.client = Client()

    def test_public_login_has_security_headers_and_deprecated_status_route_removed(self) -> None:
        response = self.client.get("/login/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("Content-Security-Policy", response)
        self.assertIn("script-src 'self'", response["Content-Security-Policy"])
        self.assertEqual(response["X-Frame-Options"], "DENY")
        self.assertEqual(response["X-Content-Type-Options"], "nosniff")
        self.assertContains(response, "SensIce")

        # La vista temporal de diagnóstico (/sistema/) fue retirada para producción (OWASP A05)
        status_resp = self.client.get("/sistema/")
        self.assertEqual(status_resp.status_code, 404)

    def test_health_api_returns_json_with_no_store_cache(self) -> None:
        response = self.client.get("/api/v1/health/")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        data = response.json()
        self.assertEqual(data["service"], "SensIce API")
        self.assertEqual(data["status"], "ok")
        self.assertNotIn("name", data["database"])
        self.assertNotIn("collections_count", data["database"])

    def test_password_hashing_uses_argon2_and_verifies_correctly(self) -> None:
        encoded = hash_password("SensIce2026!")
        self.assertTrue(encoded.startswith("argon2$"))
        self.assertTrue(verify_password("SensIce2026!", encoded))
        self.assertFalse(verify_password("ClaveIncorrecta", encoded))

    def test_api_key_generation_hashing_and_constant_time_verify(self) -> None:
        raw_key = generate_api_key()
        key_hash = hash_api_key(raw_key)
        self.assertNotEqual(raw_key, key_hash)
        self.assertTrue(verify_api_key(raw_key, key_hash))
        self.assertFalse(verify_api_key("clave_falsa", key_hash))

    def test_nosql_injection_payload_is_blocked(self) -> None:
        with self.assertRaises(DomainValidationError):
            assert_safe_mongo_payload({"email": {"$ne": ""}})

    def test_csv_formula_injection_is_neutralized(self) -> None:
        self.assertEqual(sanitize_csv_cell("=CMD|' /C calc'!A0"), "'=CMD|' /C calc'!A0")
        self.assertEqual(sanitize_csv_cell("+SUM(A1:A2)"), "'+SUM(A1:A2)")
        self.assertEqual(sanitize_csv_cell("Lectura Normal"), "Lectura Normal")

    def test_temperature_range_requires_min_strictly_less_than_max(self) -> None:
        self.assertEqual(validate_temperature_range(2.0, 8.0), (2.0, 8.0))
        with self.assertRaises(DomainValidationError):
            validate_temperature_range(8.0, 8.0)
        with self.assertRaises(DomainValidationError):
            validate_temperature_range(10.0, 4.0)

    def test_append_only_repository_forbids_update_and_delete(self) -> None:
        repo = _DummyAppendOnlyRepo()
        with self.assertRaises(ImmutabilityViolationError):
            repo.update_by_id("507f1f77bcf86cd799439011", {"temperatura": 4.0})
        with self.assertRaises(ImmutabilityViolationError):
            repo.delete_by_id("507f1f77bcf86cd799439011")
