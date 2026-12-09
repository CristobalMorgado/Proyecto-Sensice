"""Pruebas del Paso 2: esquemas JSON, índices, 5 repositorios y seed idempotente."""

from datetime import datetime, timedelta, timezone

from django.test import SimpleTestCase

from apps.accounts.repositories import UsuarioRepository
from apps.inventory.repositories import InsumoRepository
from apps.monitoring.repositories import (
    EquipoRepository,
    IncidenteRepository,
    LecturaRepository,
)
from core.db.schema import (
    COLLECTION_INDEXES,
    COLLECTION_SCHEMAS,
    OFFICIAL_COLLECTIONS,
)
from core.exceptions import ImmutabilityViolationError
from core.management.commands.seed_sensice import seed_database
from core.security.hashing import verify_api_key, verify_password
from tests.fakes import FakeMongoDatabase


class Step2DatabaseAndRepositoriesTests(SimpleTestCase):
    """Valida la capa NoSQL completa sin depender de red externa."""

    def setUp(self) -> None:
        self.db = FakeMongoDatabase()

    def test_official_schema_covers_all_five_collections(self) -> None:
        expected = {
            "usuarios",
            "equipos_refrigeracion",
            "insumos",
            "lecturas_termicas",
            "incidentes_alertas",
        }
        self.assertEqual(set(OFFICIAL_COLLECTIONS), expected)
        self.assertEqual(set(COLLECTION_SCHEMAS.keys()), expected)
        self.assertEqual(set(COLLECTION_INDEXES.keys()), expected)

    def test_seed_database_is_idempotent_and_hashes_secrets(self) -> None:
        first_run = seed_database(self.db, with_sample_data=True)
        self.assertTrue(first_run["admin_created"])
        self.assertTrue(first_run["equipment_created"])
        self.assertIsNotNone(first_run["generated_api_key"])
        self.assertEqual(first_run["sample_insumos_created"], 2)
        self.assertEqual(first_run["sample_lecturas_created"], 3)

        # Verificar que en BD nunca se guardan contraseñas ni API Keys en texto plano
        user_repo = UsuarioRepository(database=self.db)
        admin = user_repo.find_by_email(first_run["admin_email"])
        self.assertIsNotNone(admin)
        self.assertEqual(admin["rol"], "ADMIN")
        self.assertTrue(admin["password_hash"].startswith("argon2$"))
        if first_run["generated_admin_password"]:
            self.assertTrue(
                verify_password(first_run["generated_admin_password"], admin["password_hash"])
            )

        equipo_repo = EquipoRepository(database=self.db)
        equipo = equipo_repo.find_by_code(first_run["equipment_code"])
        self.assertIsNotNone(equipo)
        self.assertNotEqual(equipo["api_key_hash"], first_run["generated_api_key"])
        self.assertTrue(verify_api_key(first_run["generated_api_key"], equipo["api_key_hash"]))

        # Segunda ejecución debe ser idempotente (no duplica nada)
        second_run = seed_database(self.db, with_sample_data=True)
        self.assertFalse(second_run["admin_created"])
        self.assertFalse(second_run["equipment_created"])
        self.assertIsNone(second_run["generated_api_key"])
        self.assertEqual(second_run["sample_insumos_created"], 0)
        self.assertEqual(second_run["sample_lecturas_created"], 0)

        existing_cols = set(self.db.list_collection_names())
        self.assertEqual(len(OFFICIAL_COLLECTIONS), 5)
        for col_name in OFFICIAL_COLLECTIONS:
            self.assertIn(col_name, existing_cols)
            self.assertGreaterEqual(len(list(self.db[col_name].list_indexes())), 2)

    def test_lecturas_repository_is_strictly_append_only(self) -> None:
        seed_database(self.db)
        equipo = EquipoRepository(database=self.db).find_by_code("VET_COOLER_01")
        lectura_repo = LecturaRepository(database=self.db)

        lectura_id = lectura_repo.record_reading(
            equipo_id=equipo["_id"],
            temperatura=4.5,
            estado_energia="NORMAL",
            evento="NORMAL",
        )
        self.assertEqual(len(lectura_repo.get_latest(equipo["_id"], limit=5)), 1)

        with self.assertRaises(ImmutabilityViolationError):
            lectura_repo.update_by_id(lectura_id, {"temperatura": 2.0})
        with self.assertRaises(ImmutabilityViolationError):
            lectura_repo.delete_by_id(lectura_id)

    def test_incidentes_forbid_editing_or_deleting_but_allow_marcar_atendido(self) -> None:
        seed_info = seed_database(self.db)
        admin = UsuarioRepository(database=self.db).find_by_email(seed_info["admin_email"])
        equipo = EquipoRepository(database=self.db).find_by_code("VET_COOLER_01")
        lectura_id = LecturaRepository(database=self.db).record_reading(
            equipo_id=equipo["_id"],
            temperatura=11.4,
            estado_energia="CORTE_220V",
            evento="CRITICO",
        )

        inc_repo = IncidenteRepository(database=self.db)
        inc_id = inc_repo.create_incident(
            equipo_id=equipo["_id"],
            lectura_id=lectura_id,
            usuarios_notificados=[admin["_id"]],
            tipo_alerta="CORTE_220V",
            temperatura_registrada=11.4,
        )

        with self.assertRaises(ImmutabilityViolationError):
            inc_repo.update_by_id(inc_id, {"tipo_alerta": "NORMAL"})
        with self.assertRaises(ImmutabilityViolationError):
            inc_repo.delete_by_id(inc_id)

        self.assertEqual(len(inc_repo.get_active_incidents(equipo["_id"])), 1)
        changed = inc_repo.marcar_atendido(
            inc_id,
            usuario_id=admin["_id"],
            usuario_nombre=admin["nombre"],
            nota_atencion="Grupo electrógeno activado.",
        )
        self.assertTrue(changed)
        self.assertEqual(len(inc_repo.get_active_incidents(equipo["_id"])), 0)

        saved = inc_repo.find_by_id(inc_id)
        self.assertEqual(saved["estado"], "ATENDIDO")
        self.assertEqual(saved["atendido_por"], admin["_id"])
        self.assertEqual(saved["tipo_alerta"], "CORTE_220V")

    def test_insumos_logical_deletion_preserves_record(self) -> None:
        seed_info = seed_database(self.db)
        admin = UsuarioRepository(database=self.db).find_by_email(seed_info["admin_email"])
        equipo = EquipoRepository(database=self.db).find_by_code("VET_COOLER_01")
        insumo_repo = InsumoRepository(database=self.db)

        insumo_id = insumo_repo.create_insumo(
            equipo_id=equipo["_id"],
            usuario_id=admin["_id"],
            nombre="Vacuna Séxtuple Canina",
            temp_min=2.0,
            temp_max=8.0,
            stock=30,
            precio_unitario=9500,
            fecha_vencimiento=datetime.now(timezone.utc) + timedelta(days=90),
        )
        self.assertEqual(len(insumo_repo.list_active_by_equipment(equipo["_id"])), 1)

        insumo_repo.dar_de_baja(insumo_id)
        self.assertEqual(len(insumo_repo.list_active_by_equipment(equipo["_id"])), 0)
        # El documento permanece en BD con activo=False para trazabilidad
        stored = insumo_repo.find_by_id(insumo_id)
        self.assertIsNotNone(stored)
        self.assertFalse(stored["activo"])
