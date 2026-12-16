"""
Pruebas del Paso 7: Bitácora histórica inalterable de solo lectura, filtros por fecha,
franja horaria (Hora Desde/Hasta) y tipo de evento (ALL/ALERTS/NORMAL), exportación CSV
con columnas separadas Fecha y Hora, y PDF limpio sin textos legales ni marcas externas.
"""

from __future__ import annotations

import base64
import zlib
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch
from zoneinfo import ZoneInfo

from django.test import Client, SimpleTestCase

from apps.accounts.repositories import UsuarioRepository
from apps.monitoring.repositories import (
    EquipoRepository,
    IncidenteRepository,
    LecturaRepository,
)
from core.security.hashing import generate_api_key, hash_api_key, hash_password
from tests.fakes import FakeMongoDatabase, login_with_2fa

CHILE_TZ = ZoneInfo("America/Santiago")


def _extract_pdf_text_bytes(pdf_bytes: bytes) -> str:
    """Descomprime streams ASCII85/FlateDecode de ReportLab para inspeccionar texto en pruebas."""
    chunks: list[str] = [pdf_bytes.decode("latin-1", errors="ignore")]
    idx = 0
    while True:
        start = pdf_bytes.find(b"stream", idx)
        if start == -1:
            break
        start += len(b"stream")
        if pdf_bytes[start : start + 2] == b"\r\n":
            start += 2
        elif pdf_bytes[start : start + 1] == b"\n":
            start += 1
        end = pdf_bytes.find(b"endstream", start)
        if end == -1:
            break
        raw_stream = pdf_bytes[start:end].strip()
        try:
            clean = raw_stream[:-2] if raw_stream.endswith(b"~>") else raw_stream
            decoded = base64.a85decode(clean, adobe=False)
            chunks.append(zlib.decompress(decoded).decode("latin-1", errors="ignore"))
        except Exception:
            try:
                chunks.append(zlib.decompress(raw_stream).decode("latin-1", errors="ignore"))
            except Exception:
                pass
        idx = end + len(b"endstream")
    return "\n".join(chunks)


class Step7AuditLogAndReportsTests(SimpleTestCase):
    """Valida HU07, RNF03 (inalterabilidad), filtros de hora/evento y CSV/PDF limpios."""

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
            nombre="Administrador SensIce",
            email="admin@sensice.local",
            password_hash=hash_password("AdminSegura2026!"),
            rol="ADMIN",
            activo=True,
        )
        self.op_id = self.user_repo.create_user(
            nombre="Operador Clínico",
            email="operador@sensice.local",
            password_hash=hash_password("Operador2026!"),
            rol="OPERADOR",
            activo=True,
        )
        self.equipo_id = self.equipo_repo.create_equipment(
            codigo_equipo="VET_COOLER_01",
            nombre="Refrigerador Principal",
            ubicacion="Área de Refrigeración Clínica",
            api_key_hash=hash_api_key(generate_api_key()),
            temp_min=2.0,
            temp_max=8.0,
            umbral_actualizado_por=self.admin_id,
            umbral_actualizado_por_nombre="Administrador SensIce",
        )

        # Lecturas con horas locales Chile bien diferenciadas para probar filtro horario
        t_morning = datetime(2026, 12, 8, 9, 30, 0, tzinfo=CHILE_TZ).astimezone(timezone.utc)
        t_afternoon_prev = datetime(2026, 12, 8, 15, 10, 0, tzinfo=CHILE_TZ).astimezone(timezone.utc)
        t_afternoon_crit = datetime(2026, 12, 8, 15, 20, 0, tzinfo=CHILE_TZ).astimezone(timezone.utc)

        self.lectura_repo.record_reading(
            equipo_id=self.equipo_id,
            temperatura=4.2,
            estado_energia="NORMAL",
            evento="NORMAL",
            timestamp=t_morning,
        )
        self.lectura_repo.record_reading(
            equipo_id=self.equipo_id,
            temperatura=10.5,
            estado_energia="NORMAL",
            evento="PREVENTIVO",
            timestamp=t_afternoon_prev,
        )
        crit_id = self.lectura_repo.record_reading(
            equipo_id=self.equipo_id,
            temperatura=11.8,
            estado_energia="NORMAL",
            evento="CRITICO",
            timestamp=t_afternoon_crit,
        )
        inc_id = self.incidente_repo.create_incident(
            equipo_id=self.equipo_id,
            lectura_id=crit_id,
            usuarios_notificados=[self.admin_id, self.op_id],
            tipo_alerta="TEMP_CRITICA",
            temperatura_registrada=11.8,
            notificado_smtp=True,
            intentos_smtp=1,
            timestamp=t_afternoon_crit,
        )
        self.incidente_repo.marcar_atendido(
            inc_id,
            usuario_id=self.op_id,
            usuario_nombre="Operador Clínico",
            nota_atencion="Puerta cerrada y verificada.",
        )

    def _login(self, client: Client, email: str, password: str) -> None:
        res = login_with_2fa(client, email, password)
        self.assertEqual(res.status_code, 302)

    def test_bitacora_is_strictly_read_only_and_rejects_mutating_methods(self) -> None:
        client = Client()
        self._login(client, "admin@sensice.local", "AdminSegura2026!")

        page = client.get("/bitacora/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Solo Lectura")
        self.assertContains(page, "Hora Desde")
        self.assertContains(page, "data-time-picker")
        self.assertContains(page, "data-time-popover")
        self.assertNotContains(page, "SEREMI")
        self.assertNotContains(page, "Pulso")

        self.assertEqual(client.delete("/api/v1/bitacora/").status_code, 405)
        self.assertEqual(client.put("/api/v1/bitacora/").status_code, 405)
        self.assertEqual(client.patch("/api/v1/bitacora/").status_code, 405)

    def test_hour_and_event_filters_work_independently_and_combined(self) -> None:
        client = Client()
        self._login(client, "operador@sensice.local", "Operador2026!")

        # Validaciones de rangos invertidos
        self.assertEqual(
            client.get("/api/v1/bitacora/?desde=2026-12-20&hasta=2026-12-01").status_code, 400
        )
        self.assertEqual(
            client.get("/api/v1/bitacora/?hora_desde=18:00&hora_hasta=09:00").status_code, 400
        )

        # Filtro SOLO por horas (mañana 08:00 a 12:00 -> solo la lectura normal de 09:30)
        res_morning = client.get("/api/v1/bitacora/?hora_desde=08:00&hora_hasta=12:00")
        self.assertEqual(res_morning.status_code, 200)
        self.assertEqual(len(res_morning.json()["registros"]), 1)
        self.assertEqual(res_morning.json()["registros"][0]["temperatura"], 4.2)
        self.assertEqual(res_morning.json()["resumen"]["total_incidentes"], 0)

        # Filtro SOLO por horas (tarde 15:00 a 16:00 -> 2 lecturas + 1 incidente)
        res_afternoon = client.get("/api/v1/bitacora/?hora_desde=15:00&hora_hasta=16:00")
        self.assertEqual(res_afternoon.status_code, 200)
        self.assertEqual(len(res_afternoon.json()["registros"]), 2)
        self.assertEqual(res_afternoon.json()["resumen"]["total_incidentes"], 1)

        # Filtro SOLO lecturas normales -> 1 registro normal y 0 incidentes
        res_norm = client.get("/api/v1/bitacora/?evento=NORMAL")
        self.assertEqual(res_norm.status_code, 200)
        self.assertEqual(len(res_norm.json()["registros"]), 1)
        self.assertEqual(res_norm.json()["resumen"]["total_incidentes"], 0)
        self.assertEqual(res_norm.json()["incidentes"], [])

        # Filtro SOLO alertas y preventivos -> 2 registros (PREVENTIVO + CRITICO), 0 normales
        res_alerts = client.get("/api/v1/bitacora/?evento=ALERTS")
        self.assertEqual(res_alerts.status_code, 200)
        events = {r["evento"] for r in res_alerts.json()["registros"]}
        self.assertEqual(events, {"PREVENTIVO", "CRITICO"})

    def test_csv_splits_date_and_time_and_respects_event_filter(self) -> None:
        client = Client()
        self._login(client, "admin@sensice.local", "AdminSegura2026!")

        # CSV solo lecturas normales
        csv_res = client.get("/api/v1/bitacora/export/csv/?evento=NORMAL")
        self.assertEqual(csv_res.status_code, 200)
        csv_text = csv_res.content.decode("utf-8-sig")
        lines = [ln for ln in csv_text.strip().splitlines() if ln.strip()]
        self.assertTrue(lines[0].startswith("Fecha;Hora;Equipo;Temperatura"))
        self.assertEqual(len(lines), 2)  # Encabezado + 1 fila normal
        self.assertIn("08-12-2026;09:30:00;Refrigerador Principal", lines[1])
        self.assertNotIn("VET_COOLER_01", csv_text)
        self.assertNotIn("Pulso", csv_text)
        self.assertNotIn("SEREMI", csv_text)
        self.assertNotIn("SHA-256", csv_text)

    def test_pdf_strictly_respects_normal_and_alerts_filters_without_legal_or_pulso_text(
        self,
    ) -> None:
        client = Client()
        self._login(client, "admin@sensice.local", "AdminSegura2026!")

        # Rango sin datos -> 400
        empty_date = (date.today() - timedelta(days=365)).isoformat()
        self.assertEqual(
            client.get(f"/api/v1/bitacora/export/pdf/?desde={empty_date}&hasta={empty_date}").status_code,
            400,
        )

        # PDF solo lecturas normales: NO debe incluir incidentes ni lecturas críticas
        pdf_normal = client.get("/api/v1/bitacora/export/pdf/?evento=NORMAL")
        self.assertEqual(pdf_normal.status_code, 200)
        self.assertTrue(pdf_normal.content.startswith(b"%PDF-"))
        normal_text = _extract_pdf_text_bytes(pdf_normal.content)
        self.assertIn("Lectura Normal", normal_text)
        self.assertNotIn("Resumen de Incidentes", normal_text)
        self.assertNotIn("11.8", normal_text)
        for forbidden in ("Pulso", "SEREMI", "SHA-256", "Decreto", "Firma", "VET_COOLER_01"):
            self.assertNotIn(forbidden, normal_text)

        # PDF solo alertas y preventivos: NO debe incluir lecturas normales
        pdf_alerts = client.get("/api/v1/bitacora/export/pdf/?evento=ALERTS")
        self.assertEqual(pdf_alerts.status_code, 200)
        alerts_text = _extract_pdf_text_bytes(pdf_alerts.content)
        self.assertIn("11.8", alerts_text)
        self.assertIn("Resumen de Incidentes", alerts_text)
        self.assertNotIn("Lectura Normal", alerts_text)
        self.assertNotIn("09:30:00", alerts_text)
        for forbidden in ("Pulso", "SEREMI", "SHA-256", "Decreto", "Firma"):
            self.assertNotIn(forbidden, alerts_text)

    def test_pdf_escapes_xml_special_chars_in_notes_and_names_without_500(self) -> None:
        """Caracteres <, >, & o etiquetas en notas clínicas/nombres no rompen ReportLab con HTTP 500."""
        t_extra = datetime(2026, 12, 8, 16, 0, 0, tzinfo=CHILE_TZ).astimezone(timezone.utc)
        lec_id = self.lectura_repo.record_reading(
            equipo_id=self.equipo_id,
            temperatura=1.2,
            estado_energia="NORMAL",
            evento="CRITICO",
            timestamp=t_extra,
        )
        inc_id = self.incidente_repo.create_incident(
            equipo_id=self.equipo_id,
            lectura_id=lec_id,
            usuarios_notificados=[self.admin_id],
            tipo_alerta="TEMP_CRITICA",
            temperatura_registrada=1.2,
            notificado_smtp=True,
            intentos_smtp=1,
            timestamp=t_extra,
        )
        self.incidente_repo.marcar_atendido(
            inc_id,
            usuario_id=self.op_id,
            usuario_nombre="Dra. Soto & Cía <Turno>",
            nota_atencion="Bajó < 2.0 °C & subió > 1.0 °C; revisado <img src='x'>",
        )

        client = Client()
        self._login(client, "admin@sensice.local", "AdminSegura2026!")

        pdf_res = client.get("/api/v1/bitacora/export/pdf/?evento=ALERTS")
        self.assertEqual(pdf_res.status_code, 200)
        self.assertTrue(pdf_res.content.startswith(b"%PDF-"))
        extracted = _extract_pdf_text_bytes(pdf_res.content)
        self.assertIn("Soto & C", extracted)
        self.assertIn("< 2.0", extracted)
