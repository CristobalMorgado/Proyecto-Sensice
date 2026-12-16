"""
Pruebas del Paso 6: Mini-Inventario de medicamentos y vacunas (HU03 / RF05 / CU03).
Valida acceso ADMIN/OPERADOR, rechazo de negativos/fechas vencidas/rangos inválidos,
valorización CLP y baja lógica preservando el historial en MongoDB.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from unittest.mock import patch

from django.test import Client, SimpleTestCase

from apps.accounts.repositories import UsuarioRepository
from apps.inventory.repositories import InsumoRepository
from apps.monitoring.repositories import EquipoRepository
from core.security.hashing import generate_api_key, hash_api_key, hash_password
from tests.fakes import FakeMongoDatabase, login_with_2fa


class Step6InventoryTests(SimpleTestCase):
    """Valida reglas funcionales y de seguridad del módulo de inventario."""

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
        self.equipo_id = self.equipo_repo.create_equipment(
            codigo_equipo="VET_COOLER_01",
            nombre="Refrigerador Principal",
            ubicacion="Área de Refrigeración Clínica",
            api_key_hash=hash_api_key(generate_api_key()),
            temp_min=2.0,
            temp_max=8.0,
            umbral_actualizado_por=self.admin_id,
            umbral_actualizado_por_nombre="Dra. Andrea Valenzuela",
        )

    def _login(self, client: Client, email: str, password: str) -> None:
        res = login_with_2fa(client, email, password)
        self.assertEqual(res.status_code, 302)

    def test_anonymous_cannot_access_inventory_page_or_api(self) -> None:
        client = Client()
        self.assertEqual(client.get("/inventario/").status_code, 302)
        self.assertEqual(client.get("/api/v1/insumos/").status_code, 403)

    def test_operador_full_crud_and_logical_delete_with_valuation(self) -> None:
        client = Client()
        self._login(client, "operador@sensice.local", "Operador2026!")

        page = client.get("/inventario/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Inventario de Medicamentos y Vacunas")

        future_date = (date.today() + timedelta(days=120)).isoformat()
        create_res = client.post(
            "/api/v1/insumos/",
            data=json.dumps(
                {
                    "nombre": "Vacuna Séxtuple Canina",
                    "lote": "VAC-2026-99",
                    "temp_min": 2.0,
                    "temp_max": 8.0,
                    "stock": 20,
                    "precio_unitario": 10000,
                    "fecha_vencimiento": future_date,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(create_res.status_code, 201)
        created = create_res.json()["insumo"]
        insumo_id = created["id"]
        self.assertEqual(created["valor_total"], 200000)
        self.assertTrue(created["compatible_equipo"])

        # Listado y valorización total
        list_res = client.get("/api/v1/insumos/")
        self.assertEqual(list_res.status_code, 200)
        self.assertEqual(list_res.json()["resumen"]["valor_total_clp"], 200000)
        self.assertEqual(list_res.json()["resumen"]["total_activos"], 1)

        # Editar stock y precio
        upd_res = client.put(
            f"/api/v1/insumos/{insumo_id}/",
            data=json.dumps(
                {
                    "nombre": "Vacuna Séxtuple Canina (Refuerzo)",
                    "lote": "VAC-2026-99",
                    "temp_min": 2.0,
                    "temp_max": 8.0,
                    "stock": 15,
                    "precio_unitario": 11000,
                    "fecha_vencimiento": future_date,
                }
            ),
            content_type="application/json",
        )
        self.assertEqual(upd_res.status_code, 200)
        self.assertEqual(upd_res.json()["insumo"]["valor_total"], 165000)

        # Baja lógica (DELETE -> activo=False, el documento sigue en BD)
        del_res = client.delete(f"/api/v1/insumos/{insumo_id}/")
        self.assertEqual(del_res.status_code, 200)
        self.assertFalse(del_res.json()["insumo"]["activo"])

        # Activos = 0, pero con include_inactive=true sigue existiendo el respaldo
        self.assertEqual(len(client.get("/api/v1/insumos/").json()["insumos"]), 0)
        self.assertEqual(len(client.get("/api/v1/insumos/?include_inactive=true").json()["insumos"]), 1)
        stored = self.insumo_repo.find_by_id(insumo_id)
        self.assertIsNotNone(stored)
        self.assertFalse(stored["activo"])

    def test_rejects_invalid_values_negative_expired_or_bad_range(self) -> None:
        client = Client()
        self._login(client, "admin@sensice.local", "AdminSegura2026!")

        future_date = (date.today() + timedelta(days=90)).isoformat()
        past_date = (date.today() - timedelta(days=5)).isoformat()

        invalid_payloads = [
            # Stock 0 en creación (CU03 Exc. 1)
            {
                "nombre": "Vacuna Test",
                "temp_min": 2.0,
                "temp_max": 8.0,
                "stock": 0,
                "precio_unitario": 5000,
                "fecha_vencimiento": future_date,
            },
            # Precio negativo
            {
                "nombre": "Vacuna Test",
                "temp_min": 2.0,
                "temp_max": 8.0,
                "stock": 5,
                "precio_unitario": -100,
                "fecha_vencimiento": future_date,
            },
            # temp_min >= temp_max
            {
                "nombre": "Vacuna Test",
                "temp_min": 8.0,
                "temp_max": 2.0,
                "stock": 5,
                "precio_unitario": 5000,
                "fecha_vencimiento": future_date,
            },
            # Fecha expirada
            {
                "nombre": "Vacuna Vencida",
                "temp_min": 2.0,
                "temp_max": 8.0,
                "stock": 5,
                "precio_unitario": 5000,
                "fecha_vencimiento": past_date,
            },
            # Nombre vacío
            {
                "nombre": "",
                "temp_min": 2.0,
                "temp_max": 8.0,
                "stock": 5,
                "precio_unitario": 5000,
                "fecha_vencimiento": future_date,
            },
        ]

        for payload in invalid_payloads:
            res = client.post(
                "/api/v1/insumos/",
                data=json.dumps(payload),
                content_type="application/json",
            )
            self.assertEqual(res.status_code, 400, f"Debió rechazar payload: {payload}")

        self.assertEqual(self.insumo_repo.count(), 0)

    def test_newly_added_items_appear_first_consecutively_and_header_filters_render(self) -> None:
        """Verifica orden LIFO consecutivo (el último agregado sale primero) y botones de filtro en encabezados."""
        client = Client()
        self._login(client, "admin@sensice.local", "AdminSegura2026!")

        page_html = client.get("/inventario/").content.decode("utf-8")
        for col_key in ("nombre", "rango", "stock", "precio", "vencimiento"):
            self.assertIn(f'data-inv-col-btn="{col_key}"', page_html)
            self.assertIn(f'data-inv-popover="{col_key}"', page_html)

        names_in_creation_order = ["Vacuna Primero", "Vacuna Segundo", "Vacuna Tercero"]
        for idx, name in enumerate(names_in_creation_order, start=1):
            res = client.post(
                "/api/v1/insumos/",
                data=json.dumps(
                    {
                        "nombre": name,
                        "lote": f"LOTE-{idx}",
                        "temp_min": 2.0,
                        "temp_max": 8.0,
                        "stock": idx * 5,
                        "precio_unitario": 8000,
                        "fecha_vencimiento": (date.today() + timedelta(days=30 * idx)).isoformat(),
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(res.status_code, 201)

        listed = client.get("/api/v1/insumos/").json()["insumos"]
        self.assertEqual(
            [item["nombre"] for item in listed],
            ["Vacuna Tercero", "Vacuna Segundo", "Vacuna Primero"],
        )
