"""
Comando idempotente para inicializar MongoDB Atlas (sensice_db):
- Crea las 5 colecciones oficiales con validadores $jsonSchema e índices.
- Crea el usuario ADMIN inicial (contraseña hasheada con Argon2id).
- Registra el equipo piloto VET_COOLER_01 con API Key de 256 bits (almacena solo SHA-256).
- Opcionalmente (--with-sample-data) inserta insumos y lecturas normales de ejemplo.

Uso:
    python manage.py seed_sensice
    python manage.py seed_sensice --with-sample-data
    python manage.py seed_sensice --rotate-api-key
"""

from __future__ import annotations

import os
import secrets
import string
from datetime import datetime, timedelta, timezone
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from apps.accounts.repositories import UsuarioRepository
from apps.inventory.repositories import InsumoRepository
from apps.monitoring.repositories import EquipoRepository, LecturaRepository
from core.db.mongo_client import MongoConnectionManager
from core.db.schema import ensure_schema_and_indexes
from core.exceptions import DatabaseUnavailableError, DomainValidationError
from core.security.hashing import generate_api_key, hash_api_key, hash_password
from core.security.validators import validate_email_format, validate_password_strength


def _generate_strong_password(length: int = 14) -> str:
    """Genera una contraseña inicial fuerte con letras, dígitos y símbolos seguros."""
    alphabet = string.ascii_letters + string.digits + "!@#%&*"
    while True:
        candidate = "".join(secrets.choice(alphabet) for _ in range(length))
        if (
            any(c.islower() for c in candidate)
            and any(c.isupper() for c in candidate)
            and any(c.isdigit() for c in candidate)
        ):
            return candidate


def seed_database(
    database,
    *,
    with_sample_data: bool = False,
    rotate_api_key: bool = False,
) -> dict[str, Any]:
    """
    Ejecuta la inicialización idempotente de sensice_db.
    Retorna un resumen estructurado (los secretos generados solo se muestran una vez).
    """
    schema_report = ensure_schema_and_indexes(database)

    user_repo = UsuarioRepository(database=database)
    equipo_repo = EquipoRepository(database=database)
    insumo_repo = InsumoRepository(database=database)
    lectura_repo = LecturaRepository(database=database)

    admin_name = os.getenv(
        "SENSICE_INITIAL_ADMIN_NAME", "Dirección Médica Veterinaria Pulso"
    ).strip()
    admin_email = validate_email_format(
        os.getenv("SENSICE_INITIAL_ADMIN_EMAIL", "admin@veterinariapulso.cl")
    )
    env_password = os.getenv("SENSICE_INITIAL_ADMIN_PASSWORD", "").strip()

    admin_doc = user_repo.find_by_email(admin_email)
    admin_created = False
    generated_admin_password: str | None = None

    if admin_doc is None:
        if env_password:
            validate_password_strength(env_password)
            raw_admin_password = env_password
        else:
            raw_admin_password = _generate_strong_password()
            generated_admin_password = raw_admin_password

        admin_id = user_repo.create_user(
            nombre=admin_name,
            email=admin_email,
            password_hash=hash_password(raw_admin_password),
            rol="ADMIN",
            activo=True,
        )
        admin_doc = user_repo.find_by_id(admin_id)
        admin_created = True
    else:
        admin_id = admin_doc["_id"]

    equipment_code = settings.SENSICE["DEFAULT_EQUIPMENT_CODE"]
    equipment_name = settings.SENSICE["DEFAULT_EQUIPMENT_NAME"]
    equipment_location = settings.SENSICE["DEFAULT_EQUIPMENT_LOCATION"]

    equipo_doc = equipo_repo.find_by_code(equipment_code)
    equipment_created = False
    generated_api_key: str | None = None

    if equipo_doc is None:
        raw_api_key = generate_api_key()
        generated_api_key = raw_api_key
        equipo_id = equipo_repo.create_equipment(
            codigo_equipo=equipment_code,
            nombre=equipment_name,
            ubicacion=equipment_location,
            api_key_hash=hash_api_key(raw_api_key),
            temp_min=2.0,
            temp_max=8.0,
            umbral_actualizado_por=admin_id,
            umbral_actualizado_por_nombre=admin_doc["nombre"],
        )
        equipo_doc = equipo_repo.find_by_id(equipo_id)
        equipment_created = True
    else:
        equipo_id = equipo_doc["_id"]
        if rotate_api_key:
            raw_api_key = generate_api_key()
            generated_api_key = raw_api_key
            equipo_repo.rotate_api_key_hash(equipo_id, hash_api_key(raw_api_key))

    sample_insumos_created = 0
    sample_lecturas_created = 0

    if with_sample_data:
        if insumo_repo.count({"equipo_id": equipo_id, "activo": True}) == 0:
            now = datetime.now(timezone.utc)
            sample_items = [
                {
                    "nombre": "Vacuna Antirrábica Canina",
                    "lote": "VAC-2026-A01",
                    "temp_min": 2.0,
                    "temp_max": 8.0,
                    "stock": 45,
                    "precio_unitario": 12500,
                    "fecha_vencimiento": now + timedelta(days=240),
                },
                {
                    "nombre": "Insulina Veterinaria 40 UI",
                    "lote": "INS-2026-B04",
                    "temp_min": 2.0,
                    "temp_max": 8.0,
                    "stock": 18,
                    "precio_unitario": 24900,
                    "fecha_vencimiento": now + timedelta(days=180),
                },
            ]
            for item in sample_items:
                insumo_repo.create_insumo(
                    equipo_id=equipo_id,
                    usuario_id=admin_id,
                    **item,
                )
                sample_insumos_created += 1

        if lectura_repo.count({"equipo_id": equipo_id}) == 0:
            now = datetime.now(timezone.utc)
            sample_readings = [
                (now - timedelta(minutes=15), 4.1),
                (now - timedelta(minutes=10), 4.3),
                (now - timedelta(minutes=5), 4.2),
            ]
            for ts, temp in sample_readings:
                lectura_repo.record_reading(
                    equipo_id=equipo_id,
                    temperatura=temp,
                    estado_energia="NORMAL",
                    evento="NORMAL",
                    timestamp=ts,
                )
                sample_lecturas_created += 1

    return {
        "schema_report": schema_report,
        "admin_email": admin_email,
        "admin_created": admin_created,
        "generated_admin_password": generated_admin_password,
        "equipment_code": equipment_code,
        "equipment_created": equipment_created,
        "generated_api_key": generated_api_key,
        "sample_insumos_created": sample_insumos_created,
        "sample_lecturas_created": sample_lecturas_created,
    }


class Command(BaseCommand):
    help = (
        "Inicializa las 5 colecciones e índices en MongoDB Atlas (sensice_db), "
        "el usuario ADMIN y el equipo piloto VET_COOLER_01."
    )

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--with-sample-data",
            action="store_true",
            help="Inserta insumos y lecturas térmicas normales de ejemplo si las colecciones están vacías.",
        )
        parser.add_argument(
            "--rotate-api-key",
            action="store_true",
            help="Genera una nueva API Key para el equipo piloto y actualiza su hash SHA-256 en BD.",
        )

    def handle(self, *args, **options) -> None:
        try:
            db = MongoConnectionManager.get_database()
            db.command("ping")
            result = seed_database(
                db,
                with_sample_data=options["with_sample_data"],
                rotate_api_key=options["rotate_api_key"],
            )
        except (DatabaseUnavailableError, DomainValidationError) as exc:
            raise CommandError(str(exc)) from exc
        except Exception as exc:
            raise CommandError(
                f"No se pudo inicializar MongoDB Atlas ({exc.__class__.__name__}): {exc}"
            ) from exc

        self.stdout.write(self.style.SUCCESS("=== SensIce — Inicialización de sensice_db ==="))
        for col_name, info in result["schema_report"].items():
            estado = "creada" if info["created"] else "verificada"
            self.stdout.write(
                f"  - Colección '{col_name}': {estado} | índices: {len(info['indexes'])}"
            )

        if result["admin_created"]:
            self.stdout.write(
                self.style.SUCCESS(f"Usuario ADMIN creado: {result['admin_email']}")
            )
            if result["generated_admin_password"]:
                self.stdout.write(
                    self.style.WARNING(
                        "CONTRASEÑA ADMIN GENERADA (guárdala ahora, no se volverá a mostrar): "
                        f"{result['generated_admin_password']}"
                    )
                )
        else:
            self.stdout.write(f"Usuario ADMIN ya existente: {result['admin_email']}")

        if result["equipment_created"]:
            self.stdout.write(
                self.style.SUCCESS(f"Equipo piloto registrado: {result['equipment_code']}")
            )
        else:
            self.stdout.write(f"Equipo piloto verificado: {result['equipment_code']}")

        if result["generated_api_key"]:
            self.stdout.write(
                self.style.WARNING(
                    "API KEY DEL NODO IoT (guárdala ahora, en MongoDB solo se guarda su hash SHA-256): "
                    f"{result['generated_api_key']}"
                )
            )

        if options["with_sample_data"]:
            self.stdout.write(
                f"Datos de prueba insertados -> insumos: {result['sample_insumos_created']}, "
                f"lecturas térmicas: {result['sample_lecturas_created']}"
            )

        self.stdout.write(self.style.SUCCESS("Inicialización completada correctamente."))
