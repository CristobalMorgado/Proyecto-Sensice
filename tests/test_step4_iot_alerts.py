"""
Pruebas del Paso 4: Ingesta IoT autenticada por API Key, filtro anti-falsas alarmas
(1ra PREVENTIVO vs 2da consecutiva CRITICO), corte 220V inmediato, despacho SMTP
con acuse/manejo de fallos y confirmación de incidentes (HU05, HU06, HU08).
"""

from __future__ import annotations

import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.test import Client, SimpleTestCase, override_settings

from apps.accounts.repositories import UsuarioRepository
from apps.monitoring.repositories import (
    EquipoRepository,
    IncidenteRepository,
    LecturaRepository,
)
from apps.monitoring.services import ConnectivityWatchdogService, TelemetryAndAlertService
from core.notifications.smtp_service import SmtpNotificationService
from core.security.hashing import generate_api_key, hash_api_key, hash_password
from core.time_utils import to_utc_iso
from tests.fakes import FakeMongoDatabase, login_with_2fa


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
            email="admin@sensice.local",
            password_hash=hash_password("AdminSegura2026!"),
            rol="ADMIN",
            activo=True,
        )
        self.op_activo_id = self.user_repo.create_user(
            nombre="Operador Activo",
            email="activo@sensice.local",
            password_hash=hash_password("Operador2026!"),
            rol="OPERADOR",
            activo=True,
        )
        # Usuario inactivo NO debe recibir correos de alerta
        self.user_repo.create_user(
            nombre="Ex Operador",
            email="inactivo@sensice.local",
            password_hash=hash_password("Operador2026!"),
            rol="OPERADOR",
            activo=False,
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
            sent_recipients, {"admin@sensice.local", "activo@sensice.local"}
        )
        self.assertNotIn("inactivo@sensice.local", sent_recipients)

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

        # Un operador autenticado (con 2FA) confirma atención del incidente (ACTIVO -> ATENDIDO)
        op_client = Client()
        login_with_2fa(op_client, "activo@sensice.local", "Operador2026!")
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

    @patch("core.notifications.smtp_service.SmtpNotificationService.send_email")
    def test_single_global_episode_with_6c_escalation_and_recovery_email(self, mock_send) -> None:
        mock_send.return_value = (True, 1)
        service = TelemetryAndAlertService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            incidente_repo=self.incidente_repo,
            usuario_repo=self.user_repo,
            insumo_repo=None,
        )
        equipo = self.equipo_repo.find_by_id(self.equipo_id)

        # 1ra lectura alta (10.5 °C) -> PREVENTIVO, sin correo ni incidente
        service.ingest_reading(equipo=equipo, temperatura=10.5, estado_energia="NORMAL", dispatch_async=False)
        self.assertEqual(mock_send.call_count, 0)
        self.assertEqual(self.incidente_repo.count(), 0)

        # 2da lectura alta (12.0 °C) -> 1 incidente global + 1er correo inicial
        service.ingest_reading(equipo=equipo, temperatura=12.0, estado_energia="NORMAL", dispatch_async=False)
        self.assertEqual(mock_send.call_count, 1)
        self.assertEqual(self.incidente_repo.count(), 1)
        self.assertIn("ALERTA CADENA DE FRIO", mock_send.call_args.kwargs["subject"])

        # Lecturas repetidas con variación < 6 °C (12.9, 13.1, 17.5 °C) -> NO duplica incidentes ni envía spam
        for temp in (12.9, 13.1, 17.5):
            service.ingest_reading(equipo=equipo, temperatura=temp, estado_energia="NORMAL", dispatch_async=False)

        self.assertEqual(mock_send.call_count, 1)
        self.assertEqual(self.incidente_repo.count(), 1)
        active = service.list_active_incidents()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["lecturas_en_episodio"], 4)
        self.assertEqual(active[0]["ultima_temperatura"], 17.5)
        self.assertEqual(active[0]["temp_extrema"], 17.5)

        # Variación >= 6.0 °C respecto a 12.0 °C (18.1 °C -> delta 6.1 °C) -> 2do correo (escalamiento) y sigue 1 solo incidente
        service.ingest_reading(equipo=equipo, temperatura=18.1, estado_energia="NORMAL", dispatch_async=False)
        self.assertEqual(mock_send.call_count, 2)
        self.assertEqual(self.incidente_repo.count(), 1)
        self.assertIn("ESCALAMIENTO", mock_send.call_args.kwargs["subject"])

        # Regresa a rango óptimo (5.2 °C) -> 1 solo correo de normalización OK
        service.ingest_reading(equipo=equipo, temperatura=5.2, estado_energia="NORMAL", dispatch_async=False)
        self.assertEqual(mock_send.call_count, 3)
        self.assertIn("NORMALIZADO", mock_send.call_args.kwargs["subject"])

        # Siguiente lectura normal (5.0 °C) -> 0 correos adicionales
        service.ingest_reading(equipo=equipo, temperatura=5.0, estado_energia="NORMAL", dispatch_async=False)
        self.assertEqual(mock_send.call_count, 3)

    @patch("core.notifications.smtp_service.SmtpNotificationService.send_email")
    def test_power_cut_sends_single_email_and_one_restored_email(self, mock_send) -> None:
        mock_send.return_value = (True, 1)
        service = TelemetryAndAlertService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            incidente_repo=self.incidente_repo,
            usuario_repo=self.user_repo,
        )
        equipo = self.equipo_repo.find_by_id(self.equipo_id)

        # 3 lecturas consecutivas en corte 220V -> 1 solo incidente y 1 solo correo
        for _ in range(3):
            service.ingest_reading(equipo=equipo, temperatura=4.8, estado_energia="CORTE_220V", dispatch_async=False)
        self.assertEqual(self.incidente_repo.count(), 1)
        self.assertEqual(mock_send.call_count, 1)
        self.assertIn("CORTE DE LUZ", mock_send.call_args.kwargs["subject"])

        # Regresa energía 220V -> 1 correo de restauración eléctrica
        service.ingest_reading(equipo=equipo, temperatura=4.9, estado_energia="NORMAL", dispatch_async=False)
        self.assertEqual(mock_send.call_count, 2)
        self.assertIn("ENERGIA RESTAURADA", mock_send.call_args.kwargs["subject"])

    def test_global_attend_clears_legacy_duplicates_and_utc_iso_enforces_offset(self) -> None:
        from datetime import datetime

        # Verifica que datetimes naive provenientes de PyMongo siempre se serialicen con +00:00
        naive_utc = datetime(2026, 12, 11, 21, 5, 57)
        self.assertTrue(to_utc_iso(naive_utc).endswith("+00:00"))

        # Simula 3 incidentes duplicados antiguos del mismo tipo en BD
        lectura_id = self.lectura_repo.record_reading(
            equipo_id=self.equipo_id, temperatura=11.5, estado_energia="NORMAL", evento="CRITICO"
        )
        ids = [
            self.incidente_repo.create_incident(
                equipo_id=self.equipo_id,
                lectura_id=lectura_id,
                usuarios_notificados=[self.admin_id],
                tipo_alerta="TEMP_CRITICA",
                temperatura_registrada=11.5 + i,
            )
            for i in range(3)
        ]

        service = TelemetryAndAlertService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            incidente_repo=self.incidente_repo,
            usuario_repo=self.user_repo,
        )
        consolidated = service.list_active_incidents()
        self.assertEqual(len(consolidated), 1)
        self.assertEqual(consolidated[0]["incidentes_agrupados"], 3)

        # Confirmar 1 vez atiende los 3 registros activos del mismo tipo en bloque
        service.attend_incident(
            str(ids[-1]),
            actor_user={"id": str(self.admin_id), "nombre": "Dra. Andrea", "email": "admin@sensice.local", "rol": "ADMIN"},
            nota_atencion="Puerta revisada y cerrada.",
        )
        self.assertEqual(len(service.list_active_incidents()), 0)

    @patch("core.notifications.smtp_service.SmtpNotificationService.send_email")
    def test_connectivity_watchdog_offline_single_email_and_online_recovery(
        self, mock_send
    ) -> None:
        from datetime import datetime, timedelta, timezone

        mock_send.return_value = (True, 1)
        telemetry = TelemetryAndAlertService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            incidente_repo=self.incidente_repo,
            usuario_repo=self.user_repo,
        )
        watchdog = ConnectivityWatchdogService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            usuario_repo=self.user_repo,
        )

        # 1. Llega lectura normal -> ONLINE sin correos
        equipo = self.equipo_repo.find_by_id(self.equipo_id)
        telemetry.ingest_reading(
            equipo=equipo, temperatura=4.5, estado_energia="NORMAL", dispatch_async=False
        )
        fresh = self.equipo_repo.find_by_id(self.equipo_id)
        st_online = watchdog.evaluate_equipment(fresh, dispatch_async=False)
        self.assertEqual(st_online["estado"], "ONLINE")
        self.assertEqual(st_online["timeout_segundos"], 60)
        self.assertTrue(st_online["online"])
        self.assertEqual(mock_send.call_count, 0)

        # 2. Pasan 65 s (> 60 s por defecto) sin lecturas -> SIN_SENAL + 1 solo correo atómico
        future_ts = datetime.now(timezone.utc) + timedelta(seconds=65)
        st_off_1 = watchdog.evaluate_equipment(fresh, now_utc=future_ts, dispatch_async=False)
        self.assertEqual(st_off_1["estado"], "SIN_SENAL")
        self.assertFalse(st_off_1["online"])
        self.assertTrue(st_off_1["sin_senal_notificado"])
        self.assertEqual(mock_send.call_count, 1)
        self.assertIn("SIN SEÑAL", mock_send.call_args.kwargs["subject"])

        # 3. Segunda evaluación paralela NO duplica correo (claim atómico en MongoDB)
        fresh_off = self.equipo_repo.find_by_id(self.equipo_id)
        st_off_2 = watchdog.evaluate_equipment(
            fresh_off, now_utc=future_ts + timedelta(seconds=30), dispatch_async=False
        )
        self.assertEqual(st_off_2["estado"], "SIN_SENAL")
        self.assertEqual(mock_send.call_count, 1)

        # 4. Arduino vuelve a enviar -> 1 correo de CONEXIÓN RESTAURADA y vuelve ONLINE
        telemetry.ingest_reading(
            equipo=fresh_off, temperatura=4.6, estado_energia="NORMAL", dispatch_async=False
        )
        self.assertEqual(mock_send.call_count, 2)
        self.assertIn("CONEXIÓN RESTAURADA", mock_send.call_args.kwargs["subject"])
        fresh_back = self.equipo_repo.find_by_id(self.equipo_id)
        self.assertEqual(watchdog.evaluate_equipment(fresh_back, dispatch_async=False)["estado"], "ONLINE")

    @patch("core.notifications.smtp_service.SmtpNotificationService.send_email")
    def test_maintenance_mode_suppresses_offline_email_and_enforces_rbac(
        self, mock_send
    ) -> None:
        from datetime import datetime, timedelta, timezone

        mock_send.return_value = (True, 1)
        op_client = Client()
        login_with_2fa(op_client, "activo@sensice.local", "Operador2026!")

        # OPERADOR no puede modificar timeout ni modo mantenimiento (OWASP A01 -> 403)
        res_op = op_client.put(
            "/api/v1/monitor/connectivity/",
            data=json.dumps({"modo_mantenimiento": True}),
            content_type="application/json",
        )
        self.assertEqual(res_op.status_code, 403)

        # ADMIN sí puede activar Modo Mantenimiento y cambiar timeout
        admin_client = Client()
        login_with_2fa(admin_client, "admin@sensice.local", "AdminSegura2026!")
        res_admin = admin_client.put(
            "/api/v1/monitor/connectivity/",
            data=json.dumps({"timeout_segundos": 120, "modo_mantenimiento": True}),
            content_type="application/json",
        )
        self.assertEqual(res_admin.status_code, 200)
        self.assertTrue(res_admin.json()["conectividad"]["modo_mantenimiento"])
        self.assertEqual(res_admin.json()["conectividad"]["timeout_segundos"], 120)

        # Con lectura antigua en Modo Mantenimiento -> NO despacha correo Sin Señal
        telemetry = TelemetryAndAlertService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            incidente_repo=self.incidente_repo,
            usuario_repo=self.user_repo,
        )
        equipo = self.equipo_repo.find_by_id(self.equipo_id)
        telemetry.ingest_reading(
            equipo=equipo, temperatura=4.4, estado_energia="NORMAL", dispatch_async=False
        )
        watchdog = ConnectivityWatchdogService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            usuario_repo=self.user_repo,
        )
        fresh = self.equipo_repo.find_by_id(self.equipo_id)
        st_maint = watchdog.evaluate_equipment(
            fresh,
            now_utc=datetime.now(timezone.utc) + timedelta(seconds=300),
            dispatch_async=False,
        )
        self.assertEqual(st_maint["estado"], "MANTENIMIENTO")
        self.assertEqual(mock_send.call_count, 0)

        # Operador autenticado sí puede confirmar el aviso visual de Sin Señal
        res_ack = op_client.post("/api/v1/monitor/connectivity/ack/", data="{}", content_type="application/json")
        self.assertEqual(res_ack.status_code, 200)

    def test_admin_controls_sampling_interval_synced_to_arduino_and_protects_watchdog(self) -> None:
        from datetime import datetime, timedelta, timezone

        anon = Client()
        # Endpoint de configuración IoT exige X-API-Key válida (401 sin clave)
        self.assertEqual(anon.get("/api/v1/lecturas/config/").status_code, 401)

        # Con API Key válida devuelve frecuencia inicial (20 s)
        cfg_init = anon.get(
            "/api/v1/lecturas/config/",
            HTTP_X_API_KEY=self.raw_api_key,
        )
        self.assertEqual(cfg_init.status_code, 200)
        self.assertEqual(cfg_init.json()["intervalo_envio_segundos"], 20)

        # OPERADOR no puede cambiar frecuencia (403)
        op_client = Client()
        login_with_2fa(op_client, "activo@sensice.local", "Operador2026!")
        self.assertEqual(
            op_client.put(
                "/api/v1/monitor/connectivity/",
                data=json.dumps({"intervalo_envio_segundos": 10}),
                content_type="application/json",
            ).status_code,
            403,
        )

        # ADMIN cambia frecuencia a 10 s (modo presentación) y Arduino la recibe en POST /lecturas/ y GET /config/
        admin_client = Client()
        login_with_2fa(admin_client, "admin@sensice.local", "AdminSegura2026!")
        res_10 = admin_client.put(
            "/api/v1/monitor/connectivity/",
            data=json.dumps({"intervalo_envio_segundos": 10}),
            content_type="application/json",
        )
        self.assertEqual(res_10.status_code, 200)
        self.assertEqual(res_10.json()["conectividad"]["intervalo_envio_segundos"], 10)

        post_res = anon.post(
            "/api/v1/lecturas/",
            data=json.dumps({"temperatura": 4.5, "estado_energia": "NORMAL"}),
            content_type="application/json",
            HTTP_X_API_KEY=self.raw_api_key,
        )
        self.assertEqual(post_res.status_code, 200)
        self.assertEqual(post_res.json()["intervalo_envio_segundos"], 10)

        cfg_10 = anon.get("/api/v1/lecturas/config/", HTTP_X_API_KEY=self.raw_api_key)
        self.assertEqual(cfg_10.status_code, 200)
        self.assertEqual(cfg_10.json()["intervalo_envio_segundos"], 10)

        # Si ADMIN sube a 300 s (5 min), el watchdog eleva timeout efectivo a 615 s para evitar falsas alertas SIN_SENAL
        res_300 = admin_client.put(
            "/api/v1/monitor/connectivity/",
            data=json.dumps({"intervalo_envio_segundos": 300, "timeout_segundos": 60}),
            content_type="application/json",
        )
        self.assertEqual(res_300.status_code, 200)
        self.assertEqual(res_300.json()["conectividad"]["timeout_efectivo_segundos"], 615)

        watchdog = ConnectivityWatchdogService(
            equipo_repo=self.equipo_repo,
            lectura_repo=self.lectura_repo,
            usuario_repo=self.user_repo,
        )
        fresh = self.equipo_repo.find_by_id(self.equipo_id)
        # Tras 180 s (dentro del ciclo normal de 5 min), el sensor sigue ONLINE
        st_mid = watchdog.evaluate_equipment(
            fresh,
            now_utc=datetime.now(timezone.utc) + timedelta(seconds=180),
            dispatch_async=False,
        )
        self.assertEqual(st_mid["estado"], "ONLINE")


class EmailTransportTests(SimpleTestCase):
    """Valida despacho HTTPS vía puente Google Apps Script (puerto 443) y respaldo SMTP local."""

    def _sensice_cfg(self, **overrides):
        cfg = dict(settings.SENSICE)
        cfg.update(overrides)
        return cfg

    @patch("core.notifications.smtp_service.smtplib.SMTP")
    @patch("core.notifications.smtp_service.urllib.request.urlopen")
    def test_webhook_https_dispatch_sends_multi_recipient_payload_and_validates_json_ok(
        self, mock_urlopen, mock_smtp
    ) -> None:
        fake_response = MagicMock()
        fake_response.status = 200
        fake_response.read.return_value = b'{"ok": true, "sent": 2}'
        fake_response.__enter__.return_value = fake_response
        fake_response.__exit__.return_value = False
        mock_urlopen.return_value = fake_response

        cfg = self._sensice_cfg(
            EMAIL_WEBHOOK_URL="https://script.google.com/macros/s/TEST_DEPLOY/exec",
            EMAIL_WEBHOOK_SECRET="secreto-super-seguro-64",
            EMAIL_SENDER_NAME="SensIce Monitoreo",
        )
        with override_settings(SENSICE=cfg):
            self.assertEqual(SmtpNotificationService.active_transport(), "WEBHOOK_HTTPS")
            ok, attempts = SmtpNotificationService.send_email(
                recipients=[" SensIce.Veterinaria@gmail.com ", "operador.nuevo@outlook.com"],
                subject="[SensIce] Código de verificación de acceso",
                plain_body="Tu código es 654321",
                html_body="<p>654321</p>",
            )

        self.assertTrue(ok)
        self.assertEqual(attempts, 1)
        mock_smtp.assert_not_called()
        req = mock_urlopen.call_args.args[0]
        self.assertEqual(req.full_url, "https://script.google.com/macros/s/TEST_DEPLOY/exec")
        self.assertEqual(req.get_method(), "POST")
        self.assertIn("SensIce/", req.get_header("User-agent") or "")
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["secret"], "secreto-super-seguro-64")
        self.assertEqual(
            body["to"], ["sensice.veterinaria@gmail.com", "operador.nuevo@outlook.com"]
        )
        self.assertEqual(body["sender_name"], "SensIce Monitoreo")

    @patch("core.notifications.smtp_service.urllib.request.urlopen")
    def test_webhook_fails_fast_on_unauthorized_and_html_login_redirect(
        self, mock_urlopen
    ) -> None:
        fake_unauth = MagicMock()
        fake_unauth.status = 200
        fake_unauth.read.return_value = b'{"ok": false, "error": "unauthorized"}'
        fake_unauth.__enter__.return_value = fake_unauth
        fake_unauth.__exit__.return_value = False
        mock_urlopen.return_value = fake_unauth

        cfg = self._sensice_cfg(
            EMAIL_WEBHOOK_URL="https://script.google.com/macros/s/TEST_DEPLOY/exec",
            EMAIL_WEBHOOK_SECRET="secreto-incorrecto",
        )
        with override_settings(SENSICE=cfg):
            ok, attempts = SmtpNotificationService.send_email(
                recipients=["op@ejemplo.cl"],
                subject="Prueba unauthorized",
                plain_body="Texto",
                max_retries=2,
                retry_delay_seconds=0.0,
            )
        self.assertFalse(ok)
        self.assertEqual(attempts, 1)

        fake_html = MagicMock()
        fake_html.status = 200
        fake_html.read.return_value = b"<!DOCTYPE html><html>Sign in</html>"
        fake_html.__enter__.return_value = fake_html
        fake_html.__exit__.return_value = False
        mock_urlopen.return_value = fake_html

        with override_settings(SENSICE=cfg):
            ok_html, attempts_html = SmtpNotificationService.send_email(
                recipients=["op@ejemplo.cl"],
                subject="Prueba HTML",
                plain_body="Texto",
                max_retries=2,
                retry_delay_seconds=0.0,
            )
        self.assertFalse(ok_html)
        self.assertEqual(attempts_html, 1)

        # Rechaza explícitamente URL sin HTTPS (OWASP A02)
        cfg_http = self._sensice_cfg(
            EMAIL_WEBHOOK_URL="http://insecure.local/hook",
            EMAIL_WEBHOOK_SECRET="secreto",
            SMTP_HOST="",
            SMTP_USER="",
            SMTP_PASSWORD="",
        )
        with override_settings(SENSICE=cfg_http):
            self.assertEqual(SmtpNotificationService.active_transport(), "NONE")
            self.assertFalse(SmtpNotificationService.is_configured())

    @patch("core.notifications.smtp_service.urllib.request.urlopen")
    def test_webhook_retries_transient_503_and_succeeds(self, mock_urlopen) -> None:
        fake_ok = MagicMock()
        fake_ok.status = 200
        fake_ok.read.return_value = b'{"ok": true, "sent": 1}'
        fake_ok.__enter__.return_value = fake_ok
        fake_ok.__exit__.return_value = False

        mock_urlopen.side_effect = [
            urllib.error.HTTPError(
                url="https://script.google.com/macros/s/TEST_DEPLOY/exec",
                code=503,
                msg="Service Unavailable",
                hdrs=None,
                fp=io.BytesIO(b"Temporary error"),
            ),
            fake_ok,
        ]
        cfg = self._sensice_cfg(
            EMAIL_WEBHOOK_URL="https://script.google.com/macros/s/TEST_DEPLOY/exec",
            EMAIL_WEBHOOK_SECRET="secreto-super-seguro-64",
        )
        with override_settings(SENSICE=cfg):
            ok, attempts = SmtpNotificationService.send_email(
                recipients=["sensice.veterinaria@gmail.com"],
                subject="Prueba 503",
                plain_body="Contenido",
                max_retries=2,
                retry_delay_seconds=0.0,
            )

        self.assertTrue(ok)
        self.assertEqual(attempts, 2)
        self.assertEqual(mock_urlopen.call_count, 2)

    def test_active_transport_falls_back_to_smtp_when_webhook_empty(self) -> None:
        cfg = self._sensice_cfg(
            EMAIL_WEBHOOK_URL="",
            EMAIL_WEBHOOK_SECRET="",
            SMTP_HOST="smtp.gmail.com",
            SMTP_USER="sensice.veterinaria@gmail.com",
            SMTP_PASSWORD="app-password",
        )
        with override_settings(SENSICE=cfg):
            self.assertEqual(SmtpNotificationService.active_transport(), "SMTP_TLS")
            self.assertTrue(SmtpNotificationService.is_configured())

    @patch("core.notifications.smtp_service.urllib.request.urlopen")
    def test_logs_redact_six_digit_otp_codes(self, mock_urlopen) -> None:
        mock_urlopen.side_effect = urllib.error.HTTPError(
            url="https://script.google.com/macros/s/TEST_DEPLOY/exec",
            code=403,
            msg="Forbidden",
            hdrs=None,
            fp=io.BytesIO(b"Forbidden"),
        )
        cfg = self._sensice_cfg(
            EMAIL_WEBHOOK_URL="https://script.google.com/macros/s/TEST_DEPLOY/exec",
            EMAIL_WEBHOOK_SECRET="secreto-super-seguro-64",
        )
        with override_settings(SENSICE=cfg), self.assertLogs("sensice.security", level="ERROR") as cm:
            SmtpNotificationService.send_email(
                recipients=["sensice.veterinaria@gmail.com"],
                subject="[SensIce] Código: 987654",
                plain_body="987654",
                max_retries=1,
                retry_delay_seconds=0.0,
            )
        joined = "\n".join(cm.output)
        self.assertNotIn("987654", joined)
        self.assertIn("******", joined)
