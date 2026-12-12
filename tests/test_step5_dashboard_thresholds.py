"""
Pruebas del Paso 5: Dashboard en tiempo real con ventanas (recent/24h/7d),
Chart.js local bajo CSP, configuración de umbrales con auditoría y RBAC estricto (HU02, HU04).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.test import Client, SimpleTestCase

from apps.accounts.repositories import UsuarioRepository
from apps.inventory.repositories import InsumoRepository
from apps.monitoring.repositories import EquipoRepository, LecturaRepository
from core.security.hashing import generate_api_key, hash_api_key, hash_password
from tests.fakes import FakeMongoDatabase, login_with_2fa


class Step5DashboardAndThresholdsTests(SimpleTestCase):
    """Valida HU02 (monitoreo vivo), HU04 (umbrales + auditoría) y OWASP A01."""

    def setUp(self) -> None:
        self.db = FakeMongoDatabase()
        self.db_patcher = patch(
            "core.db.mongo_client.MongoConnectionManager.get_database",
            return_value=self.db,
        )
        self.db_patcher.start()
        self.addCleanup(self.db_patcher.stop)

        self.mail_patcher = patch(
            "core.notifications.smtp_service.SmtpNotificationService.send_email",
            return_value=(True, 1),
        )
        self.mail_patcher.start()
        self.addCleanup(self.mail_patcher.stop)

        self.user_repo = UsuarioRepository(database=self.db)
        self.equipo_repo = EquipoRepository(database=self.db)
        self.lectura_repo = LecturaRepository(database=self.db)
        self.insumo_repo = InsumoRepository(database=self.db)

        self.admin_id = self.user_repo.create_user(
            nombre="Dra. Andrea Valenzuela",
            email="admin@sensice.local",
            password_hash=hash_password("AdminSegura2026!"),
            rol="ADMIN",
            activo=True,
        )
        self.user_repo.create_user(
            nombre="Operador Clínico",
            email="operador@sensice.local",
            password_hash=hash_password("Operador2026!"),
            rol="OPERADOR",
            activo=True,
        )

        self.raw_api_key = generate_api_key()
        self.equipo_id = self.equipo_repo.create_equipment(
            codigo_equipo="VET_COOLER_01",
            nombre="Refrigerador Principal",
            ubicacion="Área de Refrigeración Clínica",
            api_key_hash=hash_api_key(self.raw_api_key),
            temp_min=2.0,
            temp_max=8.0,
            umbral_actualizado_por=self.admin_id,
            umbral_actualizado_por_nombre="Dra. Andrea Valenzuela",
        )

        now = datetime.now(timezone.utc)
        # 1 lectura hace 3 días (solo visible en 7d) y 2 recientes
        self.lectura_repo.record_reading(
            equipo_id=self.equipo_id,
            temperatura=3.8,
            estado_energia="NORMAL",
            evento="NORMAL",
            timestamp=now - timedelta(days=3),
        )
        self.lectura_repo.record_reading(
            equipo_id=self.equipo_id,
            temperatura=4.2,
            estado_energia="NORMAL",
            evento="NORMAL",
            timestamp=now - timedelta(minutes=10),
        )
        self.lectura_repo.record_reading(
            equipo_id=self.equipo_id,
            temperatura=4.6,
            estado_energia="NORMAL",
            evento="NORMAL",
            timestamp=now - timedelta(minutes=2),
        )

        self.insumo_repo.create_insumo(
            equipo_id=self.equipo_id,
            usuario_id=self.admin_id,
            nombre="Vacuna Antirrábica Canina",
            temp_min=2.0,
            temp_max=8.0,
            stock=40,
            precio_unitario=12500,
            fecha_vencimiento=now + timedelta(days=180),
        )

    def _login(self, client: Client, email: str, password: str) -> None:
        res = login_with_2fa(client, email, password)
        self.assertEqual(res.status_code, 302)

    def test_dashboard_renders_local_chartjs_and_live_api_windows(self) -> None:
        client = Client()
        self._login(client, "operador@sensice.local", "Operador2026!")

        page = client.get("/dashboard/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "vendor/chart.umd.min.js")
        self.assertContains(page, "Dashboard en Tiempo Real")
        self.assertContains(page, "Mínima Temperatura Registrada")
        self.assertContains(page, "chartScrollbar")
        self.assertNotContains(page, "activeIncidentsSection")
        self.assertIn("Content-Security-Policy", page)

        # Ventana 24h debe traer 2 lecturas ordenadas cronológicamente (4.2 -> 4.6)
        res_24h = client.get("/api/v1/monitor/live/?window=24h")
        self.assertEqual(res_24h.status_code, 200)
        data_24h = res_24h.json()
        self.assertEqual(len(data_24h["series"]), 2)
        self.assertEqual(data_24h["series"][0]["temperatura"], 4.2)
        self.assertEqual(data_24h["series"][1]["temperatura"], 4.6)
        self.assertEqual(data_24h["stats"]["min_temp"], 4.2)
        self.assertEqual(data_24h["stats"]["max_temp"], 4.6)
        self.assertEqual(data_24h["insumos_activos_count"], 1)

        # Ventana 7d debe incluir la lectura de hace 3 días (total 3)
        res_7d = client.get("/api/v1/monitor/live/?window=7d")
        self.assertEqual(res_7d.status_code, 200)
        self.assertEqual(len(res_7d.json()["series"]), 3)

    def test_rbac_blocks_operador_from_thresholds_page_and_put_api(self) -> None:
        op_client = Client()
        self._login(op_client, "operador@sensice.local", "Operador2026!")

        self.assertEqual(op_client.get("/umbrales/").status_code, 403)
        # Operador puede consultar GET pero NUNCA modificar PUT
        self.assertEqual(op_client.get("/api/v1/umbrales/").status_code, 200)
        res_put = op_client.put(
            "/api/v1/umbrales/",
            data=json.dumps({"temp_min": 1.0, "temp_max": 10.0}),
            content_type="application/json",
        )
        self.assertEqual(res_put.status_code, 403)

    def test_admin_updates_thresholds_validates_min_lt_max_and_audits(self) -> None:
        admin_client = Client()
        self._login(admin_client, "admin@sensice.local", "AdminSegura2026!")

        self.assertEqual(admin_client.get("/umbrales/").status_code, 200)

        # Rechaza min >= max (HU04 CA1)
        res_invalid = admin_client.put(
            "/api/v1/umbrales/",
            data=json.dumps({"temp_min": 8.0, "temp_max": 4.0}),
            content_type="application/json",
        )
        self.assertEqual(res_invalid.status_code, 400)

        # Guarda rango válido (1.5 a 6.5) -> actualiza auditoría y aplica de inmediato
        res_ok = admin_client.put(
            "/api/v1/umbrales/",
            data=json.dumps({"temp_min": 1.5, "temp_max": 6.5}),
            content_type="application/json",
        )
        self.assertEqual(res_ok.status_code, 200)
        equipo_data = res_ok.json()["equipo"]
        self.assertEqual(equipo_data["temp_min"], 1.5)
        self.assertEqual(equipo_data["temp_max"], 6.5)
        self.assertEqual(equipo_data["umbral_actualizado_por_nombre"], "Dra. Andrea Valenzuela")

        # Si el ADMIN estrecha el rango a [2.0, 4.0] cuando la última lectura fue 4.6 °C -> PREVENTIVO inmediato
        res_tight = admin_client.put(
            "/api/v1/umbrales/",
            data=json.dumps({"temp_min": 2.0, "temp_max": 4.0}),
            content_type="application/json",
        )
        self.assertEqual(res_tight.status_code, 200)
        self.assertEqual(res_tight.json()["equipo"]["estado_actual"], "PREVENTIVO")
