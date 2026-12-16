"""
Pruebas del Paso 3: Login seguro, protección anti fuerza bruta, RBAC estricto en servidor,
gestión de operadores (HU01/CU01), CSRF, Open Redirect y recuperación de contraseña (CU02).
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.test import Client, SimpleTestCase

from apps.accounts.repositories import UsuarioRepository
from apps.accounts.services import PasswordResetService
from core.exceptions import DomainValidationError
from core.security.hashing import hash_password, verify_password
from core.security.rate_limit import login_rate_limiter
from tests.fakes import FakeMongoDatabase, login_with_2fa


class Step3AccountsAndRbacTests(SimpleTestCase):
    """Valida controles OWASP A01/A02/A07 y reglas de negocio de HU01."""

    def setUp(self) -> None:
        self.db = FakeMongoDatabase()
        login_rate_limiter.clear_all()

        self.db_patcher = patch(
            "core.db.mongo_client.MongoConnectionManager.get_database",
            return_value=self.db,
        )
        self.db_patcher.start()
        self.addCleanup(self.db_patcher.stop)

        self.user_repo = UsuarioRepository(database=self.db)
        self.admin_id = self.user_repo.create_user(
            nombre="Dra. Andrea Valenzuela",
            email="admin@sensice.local",
            password_hash=hash_password("AdminSegura2026!"),
            rol="ADMIN",
            activo=True,
        )
        self.operador_id = self.user_repo.create_user(
            nombre="Carlos Operador",
            email="operador@sensice.local",
            password_hash=hash_password("Operador2026!"),
            rol="OPERADOR",
            activo=True,
        )

    def _login(self, client: Client, email: str, password: str, next_url: str = ""):
        return login_with_2fa(client, email, password, next_url=next_url)

    def test_anonymous_redirects_to_login_and_api_denied(self) -> None:
        client = Client()
        self.assertRedirects(client.get("/"), "/login/", fetch_redirect_response=False)
        res_dash = client.get("/dashboard/")
        self.assertEqual(res_dash.status_code, 302)
        self.assertIn("/login/", res_dash["Location"])

        res_api = client.get("/api/v1/operadores/")
        self.assertEqual(res_api.status_code, 403)

    def test_login_page_has_csp_and_no_hardcoded_credentials(self) -> None:
        client = Client()
        res = client.get("/login/")
        self.assertEqual(res.status_code, 200)
        self.assertIn("Content-Security-Policy", res)
        self.assertNotContains(res, "veterinariaelrosal")
        self.assertNotContains(res, "AdminSegura2026!")

    def test_admin_login_blocks_open_redirect_and_sets_httponly_cookie(self) -> None:
        client = Client()
        res = self._login(
            client,
            "admin@sensice.local",
            "AdminSegura2026!",
            next_url="https://sitio-malicioso.example/phish",
        )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(res["Location"], "/dashboard/")
        self.assertTrue(res.cookies["sensice_session"]["httponly"])

    def test_invalid_credentials_show_generic_error_and_trigger_rate_limit(self) -> None:
        client = Client()
        for _ in range(5):
            res = self._login(client, "admin@sensice.local", "ClaveMala123")
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, "Correo electrónico o contraseña incorrectos.")

        # 6to intento bloqueado por rate-limit incluso si prueba otra clave
        blocked = self._login(client, "admin@sensice.local", "AdminSegura2026!")
        self.assertEqual(blocked.status_code, 200)
        self.assertContains(blocked, "Demasiados intentos fallidos")

    def test_rbac_blocks_operador_on_page_and_api(self) -> None:
        client = Client()
        login_res = self._login(client, "operador@sensice.local", "Operador2026!")
        self.assertEqual(login_res.status_code, 302)

        # Operador puede ver /dashboard/
        self.assertEqual(client.get("/dashboard/").status_code, 200)

        # Operador NO puede entrar directamente por URL a /operadores/ (OWASP A01)
        forbidden_page = client.get("/operadores/")
        self.assertEqual(forbidden_page.status_code, 403)
        self.assertContains(forbidden_page, "Acceso Restringido", status_code=403)

        # Operador NO puede consumir API de operadores
        self.assertEqual(client.get("/api/v1/operadores/").status_code, 403)
        self.assertEqual(
            client.post(
                "/api/v1/operadores/",
                data=json.dumps({"nombre": "Hack", "email": "h@x.cl", "password": "Password123"}),
                content_type="application/json",
            ).status_code,
            403,
        )

    def test_admin_crud_operators_with_csrf_and_immediate_session_revocation(self) -> None:
        admin_client = Client(enforce_csrf_checks=True)
        # Obtener cookie CSRF desde GET /login/
        login_page = admin_client.get("/login/")
        csrf_token = login_page.cookies["sensice_csrftoken"].value

        res_login = login_with_2fa(
            admin_client,
            "admin@sensice.local",
            "AdminSegura2026!",
            csrf_token=csrf_token,
        )
        self.assertEqual(res_login.status_code, 302)

        # Solicitud API sin cabecera CSRF debe fallar con 403
        res_no_csrf = admin_client.post(
            "/api/v1/operadores/",
            data=json.dumps(
                {
                    "nombre": "Nuevo Operador",
                    "email": "nuevo@sensice.local",
                    "password": "ClaveFuerte99",
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(res_no_csrf.status_code, 403)

        # Obtener CSRF actualizado tras rotación de sesión
        op_page = admin_client.get("/operadores/")
        self.assertEqual(op_page.status_code, 200)
        csrf_api = admin_client.cookies["sensice_csrftoken"].value

        # Crear operador válido con CSRF
        res_create = admin_client.post(
            "/api/v1/operadores/",
            data=json.dumps(
                {
                    "nombre": "Camila Veterinaria",
                    "email": "camila@sensice.local",
                    "password": "ClaveFuerte99",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_api,
        )
        self.assertEqual(res_create.status_code, 201)
        created_id = res_create.json()["operador"]["id"]

        # Correo duplicado rechazado con 400
        res_dup = admin_client.post(
            "/api/v1/operadores/",
            data=json.dumps(
                {
                    "nombre": "Duplicada",
                    "email": "camila@sensice.local",
                    "password": "ClaveFuerte99",
                }
            ),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_api,
        )
        self.assertEqual(res_dup.status_code, 400)

        # Editar correo/nombre del operador
        res_patch = admin_client.patch(
            f"/api/v1/operadores/{created_id}/",
            data=json.dumps({"nombre": "Dra. Camila Soto"}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_api,
        )
        self.assertEqual(res_patch.status_code, 200)
        self.assertEqual(res_patch.json()["operador"]["nombre"], "Dra. Camila Soto")

        # La operadora inicia sesión en otro cliente
        op_client = Client()
        self.assertEqual(
            self._login(op_client, "camila@sensice.local", "ClaveFuerte99").status_code,
            302,
        )
        self.assertEqual(op_client.get("/dashboard/").status_code, 200)

        # ADMIN desactiva a la operadora -> su sesión activa se revoca de inmediato
        res_toggle = admin_client.post(
            f"/api/v1/operadores/{created_id}/toggle-status/",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_api,
        )
        self.assertEqual(res_toggle.status_code, 200)
        self.assertFalse(res_toggle.json()["operador"]["activo"])

        self.assertEqual(op_client.get("/dashboard/").status_code, 302)

        # Intento de re-login con cuenta desactivada muestra aviso CU02 Exc. 2
        relogin = self._login(op_client, "camila@sensice.local", "ClaveFuerte99")
        self.assertContains(relogin, "desactivada")

        # ADMIN no puede desactivarse a sí mismo
        res_self = admin_client.post(
            f"/api/v1/operadores/{self.admin_id}/toggle-status/",
            data=json.dumps({}),
            content_type="application/json",
            HTTP_X_CSRFTOKEN=csrf_api,
        )
        self.assertEqual(res_self.status_code, 403)

    def test_logout_requires_post_and_clears_session(self) -> None:
        client = Client()
        # Sin sesión activa, GET /logout/ redirige limpiamente a /login/ sin caer en HTTP 405
        res_anon_get = client.get("/logout/")
        self.assertEqual(res_anon_get.status_code, 302)
        self.assertEqual(res_anon_get["Location"], "/login/")

        self._login(client, "operador@sensice.local", "Operador2026!")

        # Con sesión activa, GET /logout/ NUNCA cierra la sesión (anti Logout-CSRF) y muestra confirmación (sin 405)
        res_auth_get = client.get("/logout/")
        self.assertEqual(res_auth_get.status_code, 200)
        self.assertContains(res_auth_get, "Confirmar Cierre de Sesión")
        self.assertEqual(client.get("/dashboard/").status_code, 200)

        # POST /logout/ destruye la sesión de forma efectiva
        res_logout = client.post("/logout/")
        self.assertEqual(res_logout.status_code, 302)
        self.assertEqual(res_logout["Location"], "/login/")
        self.assertEqual(client.get("/dashboard/").status_code, 302)

    def test_password_reset_token_is_single_use_and_updates_hash(self) -> None:
        service = PasswordResetService(user_repo=self.user_repo)
        user_doc = self.user_repo.find_by_id(self.operador_id)
        token = service.generate_token(user_doc)

        # Token alterado es rechazado
        with self.assertRaises(DomainValidationError):
            service.verify_token(token + "x")

        # Cambio exitoso de contraseña
        service.confirm_reset(
            token=token,
            new_password="NuevaClaveSegura2026",
            confirm_password="NuevaClaveSegura2026",
        )
        updated = self.user_repo.find_by_id(self.operador_id)
        self.assertTrue(verify_password("NuevaClaveSegura2026", updated["password_hash"]))
        self.assertEqual(updated["session_version"], 2)

        # Reutilizar el mismo token falla automáticamente (single-use)
        with self.assertRaises(DomainValidationError):
            service.verify_token(token)

    def test_2fa_blocks_dashboard_bypass_until_6_digit_code_verified_and_is_single_use(self) -> None:
        client = Client()
        captured: list[str] = []

        def _capture_email(*, recipients, subject, plain_body, html_body=None, **kwargs):
            m = re.search(r"\b(\d{6})\b", plain_body)
            if m:
                captured.append(m.group(1))
            return True, 1

        with patch(
            "core.notifications.smtp_service.SmtpNotificationService.send_email",
            side_effect=_capture_email,
        ):
            step1 = client.post(
                "/login/",
                {"email": "admin@sensice.local", "password": "AdminSegura2026!"},
            )

        self.assertEqual(step1.status_code, 302)
        self.assertEqual(step1["Location"], "/login/verificar-codigo/")
        self.assertEqual(len(captured), 1)
        otp_code = captured[0]

        # En BD jamás se guarda el código de 6 dígitos en texto plano
        stored_admin = self.user_repo.find_by_id(self.admin_id)
        self.assertIsNotNone(stored_admin["otp_2fa"])
        self.assertNotEqual(stored_admin["otp_2fa"]["hash"], otp_code)
        self.assertEqual(len(stored_admin["otp_2fa"]["hash"]), 64)

        # Anti 2FA-Bypass: antes de ingresar los 6 dígitos, /dashboard/ y API siguen bloqueados
        bypass_dash = client.get("/dashboard/")
        self.assertEqual(bypass_dash.status_code, 302)
        self.assertIn("/login/", bypass_dash["Location"])
        self.assertEqual(client.get("/api/v1/operadores/").status_code, 403)

        # Pantalla 2FA renderiza correo enmascarado y cronómetro
        verify_page = client.get("/login/verificar-codigo/")
        self.assertEqual(verify_page.status_code, 200)
        self.assertContains(verify_page, "ad***n@sensice.local")
        self.assertContains(verify_page, "otpCountdownText")

        # Ingresar los 6 dígitos correctos completa la sesión e invalida el OTP (Single-Use)
        step2 = client.post("/login/verificar-codigo/", {"otp_code": otp_code})
        self.assertEqual(step2.status_code, 302)
        self.assertEqual(step2["Location"], "/dashboard/")
        self.assertEqual(client.get("/dashboard/").status_code, 200)
        self.assertIsNone(self.user_repo.find_by_id(self.admin_id)["otp_2fa"])

    def test_2fa_code_expires_strictly_after_60_seconds(self) -> None:
        client = Client()
        captured: list[str] = []

        def _capture_email(*, recipients, subject, plain_body, html_body=None, **kwargs):
            m = re.search(r"\b(\d{6})\b", plain_body)
            if m:
                captured.append(m.group(1))
            return True, 1

        with patch(
            "core.notifications.smtp_service.SmtpNotificationService.send_email",
            side_effect=_capture_email,
        ):
            client.post("/login/", {"email": "operador@sensice.local", "password": "Operador2026!"})

        otp_code = captured[0]

        # Simular que transcurrieron 61 segundos (> 1 minuto)
        user_doc = self.user_repo.find_by_id(self.operador_id)
        expired_challenge = dict(user_doc["otp_2fa"])
        expired_challenge["expira_en"] = datetime.now(timezone.utc) - timedelta(seconds=1)
        self.user_repo.set_2fa_challenge(self.operador_id, expired_challenge)

        expired_res = client.post("/login/verificar-codigo/", {"otp_code": otp_code})
        self.assertEqual(expired_res.status_code, 200)
        self.assertContains(expired_res, "superó el tiempo máximo de 1 minuto")
        self.assertEqual(client.get("/dashboard/").status_code, 302)

    def test_2fa_locks_out_after_three_wrong_attempts_and_allows_resend_after_cooldown(self) -> None:
        client = Client()
        captured: list[str] = []

        def _capture_email(*, recipients, subject, plain_body, html_body=None, **kwargs):
            m = re.search(r"\b(\d{6})\b", plain_body)
            if m:
                captured.append(m.group(1))
            return True, 1

        with patch(
            "core.notifications.smtp_service.SmtpNotificationService.send_email",
            side_effect=_capture_email,
        ):
            client.post("/login/", {"email": "admin@sensice.local", "password": "AdminSegura2026!"})

        real_code = captured[0]
        wrong_code = "000000" if real_code != "000000" else "999999"

        # 3 intentos erróneos anulan el código activo
        for attempt in range(1, 4):
            res = client.post("/login/verificar-codigo/", {"otp_code": wrong_code})
            self.assertEqual(res.status_code, 200)

        self.assertIsNone(self.user_repo.find_by_id(self.admin_id)["otp_2fa"])

        # Incluso ingresando el código original al 4° intento ya no es aceptado
        fourth = client.post("/login/verificar-codigo/", {"otp_code": real_code})
        self.assertEqual(fourth.status_code, 302)

        # Nuevo login + prueba de reenvío de código fresco tras enfriamiento
        with patch(
            "core.notifications.smtp_service.SmtpNotificationService.send_email",
            side_effect=_capture_email,
        ):
            client.post("/login/", {"email": "admin@sensice.local", "password": "AdminSegura2026!"})
            user_doc = self.user_repo.find_by_id(self.admin_id)
            ch = dict(user_doc["otp_2fa"])
            ch["enviado_en"] = datetime.now(timezone.utc) - timedelta(seconds=25)
            self.user_repo.set_2fa_challenge(self.admin_id, ch)

            resend_res = client.post("/login/reenviar-codigo/")
            self.assertEqual(resend_res.status_code, 302)

        newest_code = captured[-1]
        ok_res = client.post("/login/verificar-codigo/", {"otp_code": newest_code})
        self.assertEqual(ok_res.status_code, 302)
        self.assertEqual(ok_res["Location"], "/dashboard/")

    def test_password_toggle_controls_present_with_dual_icons_across_all_password_forms(
        self,
    ) -> None:
        """Verifica que Login, Operadores (alta + modal) y Recuperar Clave incluyan el control accesible de ojo."""
        anon = Client()
        login_html = anon.get("/login/").content.decode("utf-8")
        self.assertIn('data-toggle-password="loginPassword"', login_html)
        self.assertIn("password-toggle__icon--show", login_html)
        self.assertIn("password-toggle__icon--hide", login_html)
        self.assertNotIn("onclick=", login_html.lower())

        token = PasswordResetService(user_repo=self.user_repo).generate_token(
            self.user_repo.find_by_id(self.operador_id)
        )
        reset_html = anon.get(f"/recuperar-clave/{token}/").content.decode("utf-8")
        self.assertIn('data-toggle-password="newPassword"', reset_html)
        self.assertIn('data-toggle-password="confirmPassword"', reset_html)
        self.assertEqual(reset_html.count("password-toggle__icon--hide"), 2)

        admin = Client()
        self._login(admin, "admin@sensice.local", "AdminSegura2026!")
        op_html = admin.get("/operadores/").content.decode("utf-8")
        self.assertIn('data-toggle-password="opPassword"', op_html)
        self.assertIn('data-toggle-password="editOpPassword"', op_html)
        self.assertEqual(op_html.count("password-toggle__icon--show"), 2)
        self.assertEqual(op_html.count("password-toggle__icon--hide"), 2)
        self.assertNotIn("onclick=", op_html.lower())
