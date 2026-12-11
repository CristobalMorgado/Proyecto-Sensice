"""
Pruebas de verificación del Paso 8:
- Auditoría OWASP Top 10 (A01, A02, A03, A04, A05, A07) extremo a extremo.
- Prueba de rendimiento PC-REND-01 (< 2,0 segundos en endpoints web y API).
- Verificación de endurecimiento de configuración de producción (Render / HTTPS).
"""

from __future__ import annotations

import importlib
import json
import os
import time
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.test import Client, SimpleTestCase

from apps.accounts.repositories import UsuarioRepository
from apps.inventory.repositories import InsumoRepository
from apps.monitoring.repositories import (
    EquipoRepository,
    IncidenteRepository,
    LecturaRepository,
)
from core.security.hashing import generate_api_key, hash_api_key, hash_password
from core.security.rate_limit import login_rate_limiter
from tests.fakes import FakeMongoDatabase, login_with_2fa


class Step8SecurityAndPerformanceTests(SimpleTestCase):
    """Valida controles OWASP Top 10, latencia PC-REND-01 y configuración productiva."""

    def setUp(self) -> None:
        login_rate_limiter.clear_all()
        self.fake_db = FakeMongoDatabase()
        self.patcher = patch(
            "core.db.mongo_client.MongoConnectionManager.get_database",
            return_value=self.fake_db,
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

        self.mail_patcher = patch(
            "core.notifications.smtp_service.SmtpNotificationService.send_email",
            return_value=(True, 1),
        )
        self.mail_patcher.start()
        self.addCleanup(self.mail_patcher.stop)

        self.user_repo = UsuarioRepository(database=self.fake_db)
        self.equipo_repo = EquipoRepository(database=self.fake_db)
        self.insumo_repo = InsumoRepository(database=self.fake_db)
        self.lectura_repo = LecturaRepository(database=self.fake_db)
        self.incidente_repo = IncidenteRepository(database=self.fake_db)

        self.admin_id = self.user_repo.create_user(
            nombre="Administrador SensIce",
            email="admin@sensice.local",
            password_hash=hash_password("AdminSegura2026!"),
            rol="ADMIN",
            activo=True,
        )
        self.operador_id = self.user_repo.create_user(
            nombre="Operador Clínico",
            email="operador@sensice.local",
            password_hash=hash_password("Operador2026!"),
            rol="OPERADOR",
            activo=True,
        )

        self.raw_api_key = generate_api_key()
        self.equipo_id = self.equipo_repo.create_equipment(
            codigo_equipo="VET_COOLER_01",
            nombre="Refrigerador Principal de Vacunas",
            ubicacion="Área de Refrigeración Clínica",
            temp_min=2.0,
            temp_max=8.0,
            api_key_hash=hash_api_key(self.raw_api_key),
        )

        now = datetime.now(timezone.utc)
        for i in range(12):
            self.lectura_repo.record_reading(
                equipo_id=self.equipo_id,
                temperatura=4.2 + (i % 3) * 0.4,
                estado_energia="NORMAL",
                evento="NORMAL",
                timestamp=now - timedelta(minutes=5 * (12 - i)),
            )

    def _login(self, client: Client, email: str, password: str):
        return login_with_2fa(client, email, password)

    def test_owasp_a01_strict_access_control_matrix(self) -> None:
        """A01: Anónimos bloqueados en todas las vistas/APIs y OPERADOR bloqueado de módulos ADMIN."""
        anon = Client()
        protected_pages = ("/dashboard/", "/inventario/", "/bitacora/", "/operadores/", "/umbrales/")
        for route in protected_pages:
            res = anon.get(route)
            self.assertEqual(res.status_code, 302, f"Ruta {route} permitió acceso anónimo")
            self.assertIn("/login/", res["Location"])

        protected_apis = (
            "/api/v1/monitor/live/",
            "/api/v1/insumos/",
            "/api/v1/bitacora/",
            "/api/v1/operadores/",
            "/api/v1/umbrales/",
        )
        for api_route in protected_apis:
            res = anon.get(api_route)
            self.assertIn(res.status_code, (401, 403), f"API {api_route} permitió acceso anónimo")

        # OPERADOR no puede entrar a rutas de administración (403 en servidor)
        op = Client()
        self.assertEqual(self._login(op, "operador@sensice.local", "Operador2026!").status_code, 302)
        for admin_page in ("/operadores/", "/umbrales/"):
            res = op.get(admin_page)
            self.assertEqual(res.status_code, 403, f"OPERADOR pudo acceder a {admin_page}")

        # La ruta obsoleta de diagnóstico técnico debe responder 404
        self.assertEqual(op.get("/sistema/").status_code, 404)

        self.assertEqual(op.get("/api/v1/operadores/").status_code, 403)
        self.assertEqual(
            op.put(
                "/api/v1/umbrales/",
                data=json.dumps({"temp_min": 1.0, "temp_max": 9.0}),
                content_type="application/json",
            ).status_code,
            403,
        )

    def test_owasp_a03_nosql_injection_and_xss_defenses(self) -> None:
        """A03: Bloqueo de operadores NoSQL en API/IoT y ausencia de ejecución XSS en respuestas."""
        client = Client()
        self._login(client, "admin@sensice.local", "AdminSegura2026!")

        # Intento de inyección NoSQL vía API de inventario (con CSRF + 2FA válidos)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.get("/login/")
        login_csrf = csrf_client.cookies["sensice_csrftoken"].value
        login_res = login_with_2fa(
            csrf_client,
            "admin@sensice.local",
            "AdminSegura2026!",
            csrf_token=login_csrf,
        )
        self.assertEqual(login_res.status_code, 302)
        csrf_client.get("/inventario/")
        csrf_token = csrf_client.cookies["sensice_csrftoken"].value

        nosql_res = csrf_client.post(
            "/api/v1/insumos/",
            data=json.dumps(
                {
                    "nombre": {"$ne": ""},
                    "categoria": "VACUNA",
                    "stock": 5,
                    "precio": 1000,
                    "temp_min": 2.0,
                    "temp_max": 8.0,
                    "fecha_vencimiento": "2028-01-01",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_token,
        )
        self.assertEqual(nosql_res.status_code, 400)

        # Intento de inyección NoSQL en trama IoT
        iot_res = client.post(
            "/api/v1/lecturas/",
            data=json.dumps({"temperatura": {"$gt": 0}, "estado_energia": "NORMAL"}),
            content_type="application/json",
            HTTP_X_API_KEY=self.raw_api_key,
        )
        self.assertEqual(iot_res.status_code, 400)

        # Intento de XSS en email de login reflejado debe salir escapado
        xss_login = Client().post(
            "/login/",
            {"email": '<script>alert("xss")</script>@sensice.local', "password": "wrong"},
        )
        html = xss_login.content.decode("utf-8")
        self.assertNotIn('<script>alert("xss")</script>', html)

    def test_owasp_a04_a05_a07_headers_open_redirect_and_immutability(self) -> None:
        """A04/A05/A07: Cabeceras seguras estrictas, bloqueo Open Redirect y bitácora solo lectura."""
        anon = Client()

        # Open Redirect bloqueado tras completar login + 2FA (?next=https://evil.example)
        res = login_with_2fa(
            anon,
            "admin@sensice.local",
            "AdminSegura2026!",
            next_url="https://evil.example/phishing",
        )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res["Location"], "/dashboard/")

        # Verificación de cabeceras de seguridad y ausencia de inline scripts permitidos en CSP
        page = anon.get("/dashboard/")
        self.assertEqual(page.status_code, 200)
        csp = page["Content-Security-Policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertEqual(page["X-Frame-Options"], "DENY")
        self.assertEqual(page["X-Content-Type-Options"], "nosniff")
        self.assertIn("Referrer-Policy", page)
        self.assertIn("Permissions-Policy", page)

        # Cookies de sesión personalizadas con banderas seguras (sin revelar stack)
        self.assertTrue(anon.cookies["sensice_session"]["httponly"])
        self.assertEqual(anon.cookies["sensice_session"]["samesite"], "Lax")

        # Bitácora estrictamente solo lectura (A04 / RNF03)
        for method in ("put", "patch", "delete"):
            resp = getattr(anon, method)("/api/v1/bitacora/")
            self.assertEqual(resp.status_code, 405)

    def test_owasp_a02_a05_production_settings_hardening(self) -> None:
        """A02/A05: El módulo config.settings.production exige HTTPS, HSTS, DEBUG=False y clave fuerte."""
        env_patch = {
            "DJANGO_ENV": "production",
            "DJANGO_SECRET_KEY": "prod-super-secure-random-key-for-testing-sensice-2026-ok",
            "DJANGO_ALLOWED_HOSTS": "sensice-web.onrender.com",
            "RENDER_EXTERNAL_HOSTNAME": "sensice-web.onrender.com",
        }
        with patch.dict(os.environ, env_patch, clear=False):
            import config.settings.production as prod_settings

            importlib.reload(prod_settings)
            self.assertFalse(prod_settings.DEBUG)
            self.assertTrue(prod_settings.SECURE_SSL_REDIRECT)
            self.assertTrue(prod_settings.SESSION_COOKIE_SECURE)
            self.assertTrue(prod_settings.CSRF_COOKIE_SECURE)
            self.assertGreaterEqual(prod_settings.SECURE_HSTS_SECONDS, 31536000)
            self.assertIn("sensice-web.onrender.com", prod_settings.ALLOWED_HOSTS)
            self.assertIn("https://sensice-web.onrender.com", prod_settings.CSRF_TRUSTED_ORIGINS)
            self.assertIn(r"^api/v1/health/$", prod_settings.SECURE_REDIRECT_EXEMPT)

    def test_pc_rend_01_endpoints_respond_under_two_seconds(self) -> None:
        """PC-REND-01 (RNF01 / Guía 3 3.1.4): Vistas y APIs clave responden en < 2,0 s."""
        client = Client()
        self._login(client, "admin@sensice.local", "AdminSegura2026!")

        endpoints = [
            ("GET", "/login/", None, {}),
            ("GET", "/dashboard/", None, {}),
            ("GET", "/inventario/", None, {}),
            ("GET", "/bitacora/", None, {}),
            ("GET", "/api/v1/monitor/live/?window=24h", None, {}),
            ("GET", "/api/v1/insumos/", None, {}),
            ("GET", "/api/v1/bitacora/", None, {}),
            (
                "POST",
                "/api/v1/lecturas/",
                json.dumps({"temperatura": 4.9, "estado_energia": "NORMAL"}),
                {"content_type": "application/json", "HTTP_X_API_KEY": self.raw_api_key},
            ),
        ]

        for method, path, payload, kwargs in endpoints:
            t0 = time.perf_counter()
            if method == "GET":
                res = client.get(path, **kwargs)
            else:
                res = client.post(path, data=payload, **kwargs)
            elapsed = time.perf_counter() - t0
            self.assertIn(res.status_code, (200, 201, 302), f"Fallo en {method} {path}")
            self.assertLess(
                elapsed,
                2.0,
                f"PC-REND-01 incumplido en {method} {path}: {elapsed:.3f}s >= 2.0s",
            )

    def test_owasp_a05_ui_contains_no_internal_specs_or_tech_leaks(self) -> None:
        """A05: Las vistas HTML no exponen códigos académicos (HU/OWASP) ni tecnología interna."""
        forbidden_tokens = (
            "(HU0",
            "(OWASP",
            "MongoDB Atlas",
            "1.0.0-mvp",
            "RBAC Protegido",
            "(HTTP 403)",
            "Diagnóstico Técnico",
            "(Piloto)",
        )

        # Páginas públicas
        anon = Client()
        for path in ("/login/", "/recuperar-clave/"):
            html = anon.get(path).content.decode("utf-8")
            for token in forbidden_tokens:
                self.assertNotIn(token, html, f"Texto interno '{token}' visible en {path}")

        # Páginas autenticadas ADMIN
        admin = Client()
        self._login(admin, "admin@sensice.local", "AdminSegura2026!")
        for path in ("/dashboard/", "/inventario/", "/bitacora/", "/operadores/", "/umbrales/"):
            html = admin.get(path).content.decode("utf-8")
            for token in forbidden_tokens:
                self.assertNotIn(token, html, f"Texto interno '{token}' visible en {path}")

        # Página 403 para OPERADOR
        op = Client()
        self._login(op, "operador@sensice.local", "Operador2026!")
        forbidden_html = op.get("/operadores/").content.decode("utf-8")
        for token in forbidden_tokens:
            self.assertNotIn(token, forbidden_html, f"Texto interno '{token}' visible en 403")
