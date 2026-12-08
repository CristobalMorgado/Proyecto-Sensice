"""
Pruebas del Paso 4: Ingesta IoT autenticada por API Key, filtro anti-falsas alarmas
(1ra PREVENTIVO vs 2da consecutiva CRITICO), corte 220V inmediato, despacho SMTP
con acuse/manejo de fallos y confirmación de incidentes (HU05, HU06, HU08).
"""

from __future__ import annotations

import json
from unittest.mock import patch

from django.test import Client, SimpleTestCase

from apps.accounts.repositories import UsuarioRepository
from apps.monitoring.repositories import (
    EquipoRepository,
    IncidenteRepository,
    LecturaRepository,
)
from apps.monitoring.services import TelemetryAndAlertService
from core.security.hashing import generate_api_key, hash_api_key, hash_password
from tests.fakes import FakeMongoDatabase


class Step4IotAndAlertsTests(SimpleTestCase):
    """Valida flujo DS01/BPMN-01 y controles OWASP del endpoint de ingesta IoT."""

    def setUp(self) -> None:
        self.db = FakeMongoDatabase()
        self.db_patcher = patch(
            "core.db.mongo_client.MongoConnectionManager.get_database",
            return_value=self.db,
        )
        self.db_patcher.start()
        self.addCleanup(self.db_patcher.stop)

        self.user_repo = UsuarioRepository(database=self.db)
        self.equipo_repo = EquipoRepository(database=self.db)
        self.lectura_repo = LecturaRepository(database=self.db)
        self.incidente_repo = IncidenteRepository(database=self.db)

        self.admin_id = self.user_repo.create_user(
            nombre="Dra. Andrea Valenzuela",
            email="admin@veterinariapulso.cl",
            password_hash=hash_password("AdminSegura2026!"),
            rol="ADMIN",
            activo=True,
        )
        self.op_activo_id = self.user_repo.create_user(
            nombre="Operador Activo",
            email="activo@veterinariapulso.cl",
            password_hash=hash_password("Operador2026!"),
            rol="OPERADOR",
            activo=True,
        )
        # Usuario inactivo NO debe recibir correos de alerta
        self.user_repo.create_user(
            nombre="Ex Operador",
            email="inactivo@veterinariapulso.cl",
            password_hash=hash_password("Operador2026!"),
            rol="OPERADOR",
            activo=False,
        )

        self.raw_api_key = generate_api_key()
        self.equipo_id = self.equipo_repo.create_equipment(
            codigo_equipo="VET_COOLER_01",
            nombre="Refrigerador Principal",
            ubicacion="Veterinaria Pulso - Maipú",
            api_key_hash=hash_api_key(self.raw_api_key),
            temp_min=2.0,
            temp_max=8.0,
            umbral_actualizado_por=self.admin_id,
            umbral_actualizado_por_nombre="Dra. Andrea Valenzuela",
        )
        self.client = Client()

    def _post_iot(self, payload: dict, api_key: str | None = None):
        headers = {}
        if api_key is not None:
            headers["HTTP_X_API_KEY"] = api_key
        return self.client.post(
            "/api/v1/lecturas/",
            data=json.dumps(payload),
            content_type="application/json",
            **headers,
        )

    def test_rejects_missing_or_invalid_api_key_without_touching_db(self) -> None:
        r_missing = self._post_iot({"temperatura": 4.2, "estado_energia": "NORMAL"}, api_key=None)
        self.assertEqual(r_missing.status_code, 401)

        r_wrong = self._post_iot(
            {"temperatura": 4.2, "estado_energia": "NORMAL"}, api_key="clave_falsa"
        )
        self.assertEqual(r_wrong.status_code, 401)

        # Ninguna lectura debe persistirse tras rechazos 401
        self.assertEqual(self.lectura_repo.count(), 0)
        self.assertEqual(self.incidente_repo.count(), 0)

    def test_rejects_malformed_payload_or_spoofed_equipment_code(self) -> None:
        r_bad_temp = self._post_iot(
            {"temperatura": 999.0, "estado_energia": "NORMAL"}, api_key=self.raw_api_key
        )
        self.assertEqual(r_bad_temp.status_code, 400)

        r_bad_power = self._post_iot(
            {"temperatura": 4.5, "estado_energia": "INVALIDO"}, api_key=self.raw_api_key
        )
        self.assertEqual(r_bad_power.status_code, 400)

        r_spoof = self._post_iot(
            {"codigo_equipo": "OTRO_COOLER", "temperatura": 4.5, "estado_energia": "NORMAL"},
            api_key=self.raw_api_key,
        )
        self.assertEqual(r_spoof.status_code, 400)
        self.assertEqual(self.lectura_repo.count(), 0)

    def test_normal_reading_saves_append_only_and_keeps_optimo(self) -> None:
        res = self._post_iot(
            {"codigo_equipo": "VET_COOLER_01", "temperatura": 4.4, "estado_energia": "NORMAL"},
            api_key=self.raw_api_key,
        )
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["evento"], "NORMAL")
        self.assertEqual(body["estado_equipo"], "OPTIMO")
        self.assertFalse(body["alerta_activada"])
        self.assertEqual(self.lectura_repo.count(), 1)
        self.assertEqual(self.incidente_repo.count(), 0)

    @patch("core.notifications.smtp_service.SmtpNotificationService.send_email")
    def test_anti_false_alarm_filter_requires_two_consecutive_readings(self, mock_send) -> None:
        mock_send.return_value = (True, 1)
        service = TelemetryAndAlertService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            incidente_repo=self.incidente_repo,
            usuario_repo=self.user_repo,
        )
        equipo = self.equipo_repo.find_by_id(self.equipo_id)

        # 1ra lectura fuera de rango (10.5 °C) -> PREVENTIVO, HTTP 200, SIN correo
        r1 = service.ingest_reading(
            equipo=equipo, temperatura=10.5, estado_energia="NORMAL", dispatch_async=False
        )
        self.assertEqual(r1["http_status"], 200)
        self.assertEqual(r1["data"]["evento"], "PREVENTIVO")
        self.assertEqual(r1["data"]["estado_equipo"], "PREVENTIVO")
        self.assertFalse(r1["data"]["alerta_activada"])
        mock_send.assert_not_called()
        self.assertEqual(self.incidente_repo.count(), 0)

        # Si vuelve a normal (5.0 °C), reinicia el filtro y vuelve a OPTIMO
        r_ok = service.ingest_reading(
            equipo=equipo, temperatura=5.0, estado_energia="NORMAL", dispatch_async=False
        )
        self.assertEqual(r_ok["http_status"], 200)
        self.assertEqual(r_ok["data"]["estado_equipo"], "OPTIMO")
        mock_send.assert_not_called()

        # Nueva 1ra lectura fuera de rango (11.2 °C) -> otra vez PREVENTIVO sin correo
        r2 = service.ingest_reading(
            equipo=equipo, temperatura=11.2, estado_energia="NORMAL", dispatch_async=False
        )
        self.assertEqual(r2["http_status"], 200)
        self.assertEqual(r2["data"]["evento"], "PREVENTIVO")
        mock_send.assert_not_called()

        # 2da lectura CONSECUTIVA fuera de rango (11.8 °C) -> CRITICO, HTTP 201, correo SOLO a activos
        r3 = service.ingest_reading(
            equipo=equipo, temperatura=11.8, estado_energia="NORMAL", dispatch_async=False
        )
        self.assertEqual(r3["http_status"], 201)
        self.assertEqual(r3["data"]["evento"], "CRITICO")
        self.assertEqual(r3["data"]["tipo_alerta"], "TEMP_CRITICA")
        self.assertTrue(r3["data"]["alerta_activada"])
        self.assertTrue(r3["data"]["smtp_notificado"])
        mock_send.assert_called_once()

        sent_recipients = set(mock_send.call_args.kwargs["recipients"])
        self.assertEqual(
            sent_recipients, {"admin@veterinariapulso.cl", "activo@veterinariapulso.cl"}
        )
        self.assertNotIn("inactivo@veterinariapulso.cl", sent_recipients)

        saved_inc = self.incidente_repo.find_by_id(r3["data"]["incidente"]["id"])
        self.assertEqual(saved_inc["estado"], "ACTIVO")
        self.assertTrue(saved_inc["notificado_smtp"])
        self.assertEqual(saved_inc["intentos_smtp"], 1)

    @patch("core.notifications.smtp_service.SmtpNotificationService.send_email")
    def test_power_cut_triggers_immediate_alert_even_with_smtp_failure_resilience(
        self, mock_send
    ) -> None:
        # Simula fallo de SMTP tras 2 intentos -> el sistema NO debe caerse y guarda el incidente
        mock_send.return_value = (False, 2)
        service = TelemetryAndAlertService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            incidente_repo=self.incidente_repo,
            usuario_repo=self.user_repo,
        )
        equipo = self.equipo_repo.find_by_id(self.equipo_id)

        # Corte de luz en primera trama -> inmediato HTTP 201 sin esperar 2da lectura
        result = service.ingest_reading(
            equipo=equipo, temperatura=4.8, estado_energia="CORTE_220V", dispatch_async=False
        )
        self.assertEqual(result["http_status"], 201)
        self.assertEqual(result["data"]["tipo_alerta"], "CORTE_220V")
        self.assertEqual(result["data"]["estado_equipo"], "CRITICO")
        self.assertFalse(result["data"]["smtp_notificado"])

        inc_id = result["data"]["incidente"]["id"]
        saved_inc = self.incidente_repo.find_by_id(inc_id)
        self.assertEqual(saved_inc["estado"], "ACTIVO")
        self.assertEqual(saved_inc["intentos_smtp"], 2)
        self.assertFalse(saved_inc["notificado_smtp"])

    @patch("core.notifications.smtp_service.SmtpNotificationService.send_email")
    def test_boolean_energia_220v_alias_and_incident_attend_endpoint(self, mock_send) -> None:
        mock_send.return_value = (True, 1)
        # Alias booleano energia_220v: false (CU06 Alt. 1)
        with patch.object(
            TelemetryAndAlertService,
            "ingest_reading",
            wraps=TelemetryAndAlertService().ingest_reading,
        ):
            res = self._post_iot(
                {"temperatura": 5.2, "energia_220v": False},
                api_key=self.raw_api_key,
            )
        self.assertEqual(res.status_code, 201)
        inc_id = res.json()["incidente"]["id"]

        # Un operador autenticado confirma atención del incidente (ACTIVO -> ATENDIDO)
        op_client = Client()
        op_client.post(
            "/login/",
            {"email": "activo@veterinariapulso.cl", "password": "Operador2026!"},
        )
        res_list = op_client.get("/api/v1/monitor/incidents/")
        self.assertEqual(res_list.status_code, 200)
        self.assertEqual(len(res_list.json()["incidentes"]), 1)

        res_attend = op_client.post(
            f"/api/v1/monitor/incidents/{inc_id}/attend/",
            data=json.dumps({"nota_atencion": "Generador conectado."}),
            content_type="application/json",
        )
        self.assertEqual(res_attend.status_code, 200)
        self.assertEqual(res_attend.json()["incidente"]["estado"], "ATENDIDO")
        self.assertEqual(res_attend.json()["incidente"]["atendido_por_nombre"], "Operador Activo")
