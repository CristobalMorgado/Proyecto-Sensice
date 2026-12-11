# SensIce — Plataforma Web de Monitoreo de Cadena de Frío

Sistema integral **Mobile-First** para la supervisión continua (24/7) de temperatura y suministro eléctrico (220 V) en unidades de refrigeración de vacunas y medicamentos veterinarios, desarrollado para **Proyecto Integrado (TIHV43)**.

---

## Arquitectura y Módulos

- **Backend:** Django + Django REST Framework (arquitectura modular y heredable en capas: `repositories` → `services` → `serializers` → `views`).
- **Base de Datos:** MongoDB Atlas sobre TLS (`sensice_db`) con validadores `$jsonSchema` e índices dedicados sobre 5 colecciones oficiales:
  1. `usuarios` (RBAC `ADMIN` / `OPERADOR`, hashing **Argon2id**, baja lógica).
  2. `equipos_refrigeracion` (umbrales configurables, estado semafórico, API Key IoT en SHA-256).
  3. `insumos` (inventario de medicamentos y vacunas, valorización CLP, alertas de vencimiento/stock, baja lógica).
  4. `lecturas_termicas` (colección **Append-Only** inalterable).
  5. `incidentes_alertas` (alertas críticas por corte 220 V o 2 lecturas consecutivas fuera de rango, acuse SMTP y registro de atención).
- **Frontend:** Plantillas Django MVT modulares (`templates/layouts/`), CSS Mobile-First con tokens (`static/css/`), JavaScript ES6 modular (`static/js/`) y **Chart.js 4.4.7** hospedado localmente (sin CDNs externos, CSP estricta).
- **Notificaciones:** Doble transporte de correo HTML + texto plano: **Puente Privado HTTPS** vía Google Apps Script (puerto 443, compatible con Render Free y multi-destinatario con SPF/DKIM/DMARC nativos) y respaldo automático **SMTP STARTTLS** (puerto 587) en desarrollo local.
- **Reportes:** Bitácora histórica inalterable con filtros por fecha, hora y tipo de evento, exportación a **CSV** (columnas Fecha y Hora separadas, saneado contra CSV Formula Injection) y **PDF** técnico con ReportLab.
- **Firmware Hardware IoT (`firmware/sensice_node/`):** Código modular C++ para **Arduino UNO R4 WiFi** con sonda sumergible **DS18B20**, respaldo UPS continuo (**18650 Battery Shield V3**), detección inmediata de corte `220 V`, respaldo Wi-Fi a Hotspot móvil, envío **HTTPS TLS (puerto 443)** con `X-API-Key` e íconos de estado en la Matriz LED 12×8.

---

## Controles de Seguridad (OWASP Top 10)

| Control | Implementación |
|---|---|
| **A01 — Control de Acceso (RBAC)** | Revalidación de sesión, `activo` y `session_version` en servidor contra MongoDB; decoradores `require_role` / `DRF` y bloqueo 403 en servidor. |
| **A02 — Criptografía** | Contraseñas con **Argon2id**; API Keys IoT almacenadas solo como hash **SHA-256** verificado en tiempo constante; TLS obligatorio en producción (HSTS + cookies `Secure`/`HttpOnly`). |
| **A03 — Inyección y XSS** | Validación estricta DRF + `assert_safe_mongo_payload` (bloqueo NoSQL `$ne`/`$gt`), renderizado DOM seguro (`textContent`, 0% `innerHTML`), saneamiento CSV contra fórmulas. |
| **A04 — Diseño Seguro (Inmutabilidad)** | `AppendOnlyRepository` bloquea `update`/`delete` en `lecturas_termicas`; API `/api/v1/bitacora/` responde `405 Method Not Allowed` a mutaciones. |
| **A05 — Configuración Segura** | `DEBUG=False`, cabeceras `CSP` (`script-src 'self'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, `.env` excluido de Git y Docker. |
| **A07 — Autenticación** | **Doble factor (2FA) obligatorio** para `ADMIN` y `OPERADOR`: código OTP de 6 dígitos (CSPRNG) enviado por correo, guardado solo como hash **HMAC-SHA256**, válido **60 segundos**, de un solo uso y anulado al 3° intento fallido (reenvío con enfriamiento de 20 s). Además: rate limiting anti fuerza bruta (5 intentos / 5 min), protección anti Open Redirect, tokens HMAC de recuperación de un solo uso (15 min), CSRF en formularios y APIs. |

---

## Instalación Local (Windows PowerShell)

```powershell
# 1. Crear y activar entorno virtual
python -m venv venv
.\venv\Scripts\Activate.ps1

# 2. Instalar dependencias
pip install -r requirements.txt

# 3. Configurar variables de entorno
Copy-Item .env.example .env
# Editar .env con MONGODB_URI, DJANGO_SECRET_KEY y credenciales SMTP

# 4. Inicializar colecciones, índices y datos semilla (idempotente)
python manage.py seed_sensice --with-sample-data

# 5. Ejecutar pruebas automatizadas (funcionales, OWASP y rendimiento PC-REND-01)
python manage.py test

# 6. Levantar servidor local
python manage.py runserver
```

### Simulación de Nodo IoT (sin hardware físico)

```powershell
python scripts/test_iot_client.py --api-key "<API_KEY_DEL_EQUIPO>" --scenario auth-fail
python scripts/test_iot_client.py --api-key "<API_KEY_DEL_EQUIPO>" --scenario normal
python scripts/test_iot_client.py --api-key "<API_KEY_DEL_EQUIPO>" --scenario temp-alert
python scripts/test_iot_client.py --api-key "<API_KEY_DEL_EQUIPO>" --scenario power-cut
```

---

## Despliegue en Producción (Render)

El repositorio incluye [render.yaml](render.yaml) y [Dockerfile](Dockerfile) listos para despliegue con HTTPS automático, Gunicorn y WhiteNoise:

- **Build Command:** `pip install -r requirements.txt && python manage.py collectstatic --noinput`
- **Start Command:** `gunicorn config.wsgi:application --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 60 --access-logfile - --error-logfile -`
- **Health Check Path:** `/api/v1/health/`
- **Variables privadas a configurar en Render:** `DJANGO_SECRET_KEY`, `MONGODB_URI`, `EMAIL_WEBHOOK_URL`, `EMAIL_WEBHOOK_SECRET`, `DJANGO_ALLOWED_HOSTS` y `DJANGO_CSRF_TRUSTED_ORIGINS`.
