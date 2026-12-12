# SensIce — Plataforma Web de Monitoreo de Cadena de Frío

Sistema integral **Mobile-First** para la supervisión continua (24/7) de temperatura, suministro eléctrico (`220 V`) y conectividad del sensor en unidades de refrigeración de vacunas y medicamentos veterinarios, desarrollado para **Proyecto Integrado (TIHV43)**.

---

## Arquitectura y Módulos

- **Backend:** Django + Django REST Framework (arquitectura modular en capas: `repositories` → `services` → `serializers` → `views`).
- **Base de Datos:** MongoDB Atlas sobre TLS (`sensice_db`) con validadores `$jsonSchema`, datetimes UTC conscientes de zona horaria (`tz_aware=True` → conversión oficial `America/Santiago`) e índices dedicados sobre 5 colecciones oficiales:
  1. `usuarios` (RBAC `ADMIN` / `OPERADOR`, hashing **Argon2id**, desafío 2FA HMAC-SHA256, baja lógica).
  2. `equipos_refrigeracion` (umbrales térmicos, frecuencia de medición remota, watchdog de conectividad, modo mantenimiento, API Key IoT en **SHA-256**).
  3. `insumos` (inventario de medicamentos y vacunas, valorización CLP, alertas de vencimiento/stock, baja lógica).
  4. `lecturas_termicas` (colección **Append-Only** inalterable).
  5. `incidentes_alertas` (episodios globales consolidados por categoría, acuse de correo y registro de atención con auditoría).
- **Dashboard en Tiempo Real:** Plantillas Django MVT modulares (`templates/layouts/`), CSS Mobile-First con tokens (`static/css/`), JavaScript ES6 modular (`static/js/`) y **Chart.js 4.4.7** hospedado localmente (sin CDNs externos, CSP estricta):
  - **Modo Osciloscopio `1 Hz`** con avance continuo segundo a segundo, etiqueta flotante derecha, franja sombreada de **Zona Segura**, barra de scroll horizontal para explorar cualquier hora del día y control de zoom.
  - **Aislamiento visual ante corte `220 V`:** si falla el suministro eléctrico pero la temperatura sigue dentro de rango gracias a la batería de respaldo, el indicador térmico permanece en **Zona segura** mientras se alerta el corte eléctrico.
  - **Confirmación única y anti-spam:** un único banner global superior por tipo de contingencia; despacho de **1 correo inicial** al confirmar desviación térmica, nuevo aviso solo si la temperatura varía **`≥ 6,0 °C`** y **1 correo de normalización** al volver a rango seguro.
- **Vigilancia de Conectividad y Frecuencia Remota (`ADMIN`):**
  - **Watchdog `SIN SEÑAL` (`60 s` por defecto, configurable `30–3600 s`):** detecta caída de Wi-Fi/Hotspot o apagado completo del nodo sin quedar congelado en la última lectura, con reclamo atómico en MongoDB (evita correos duplicados entre workers de Gunicorn) y **Modo Mantenimiento** de 1 clic.
  - **Control remoto de frecuencia IoT (`5–1800 s`):** el `ADMIN` ajusta desde **Umbrales** cada cuántos segundos mide y envía temperatura el Arduino (ej. `10 s` para demostración en vivo o `300 s` para operación clínica), sincronizándose automáticamente sin reprogramar la placa y ajustando el umbral efectivo de `SIN SEÑAL`.
- **Notificaciones:** Doble transporte de correo HTML + texto plano: **Puente Privado HTTPS** vía Google Apps Script (puerto 443, compatible con Render Free y multi-destinatario con SPF/DKIM/DMARC nativos) y respaldo automático **SMTP STARTTLS** (puerto 587) en desarrollo local.
- **Reportes:** Bitácora histórica inalterable con filtros por fecha, franja horaria y tipo de evento, exportación a **CSV** (columnas `Fecha` y `Hora` separadas, saneado contra CSV Formula Injection) y **PDF** técnico con ReportLab.
- **Firmware Hardware IoT (`firmware/sensice_node/`):** Código modular C++ para **Arduino UNO R4 WiFi** con sonda sumergible **DS18B20**, respaldo UPS continuo (**18650 Battery Shield V3**), detección inmediata de corte `220 V`, respaldo Wi-Fi a Hotspot móvil, sincronización remota de frecuencia, envío **HTTPS TLS (puerto 443)** con `X-API-Key` e íconos en la Matriz LED 12×8.

---

## Controles de Seguridad (OWASP Top 10)

| Control | Implementación |
|---|---|
| **A01 — Control de Acceso (RBAC)** | Revalidación de sesión, `activo` y `session_version` en servidor contra MongoDB en cada solicitud; decoradores `require_role` / permisos DRF y bloqueo `403` en servidor. |
| **A02 — Criptografía** | Contraseñas con **Argon2id**; API Keys IoT almacenadas solo como hash **SHA-256** verificado en tiempo constante; TLS obligatorio en producción (HSTS + cookies `Secure`/`HttpOnly`). |
| **A03 — Inyección y XSS** | Validación estricta DRF + `assert_safe_mongo_payload` (bloqueo NoSQL `$ne`/`$gt`), renderizado DOM seguro (`textContent`, 0% `innerHTML`), saneamiento CSV contra fórmulas. |
| **A04 — Diseño Seguro (Inmutabilidad)** | `AppendOnlyRepository` bloquea `update`/`delete` en `lecturas_termicas`; API `/api/v1/bitacora/` responde `405 Method Not Allowed` a mutaciones. |
| **A05 — Configuración Segura** | `DEBUG=False`, cabeceras `CSP` estrictas (`script-src 'self'; style-src 'self'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, salud pública sin exponer nombres internos de BD, `.env` y `config.h` excluidos de Git y Docker. |
| **A07 — Autenticación** | **Doble factor (2FA) obligatorio** para `ADMIN` y `OPERADOR`: código OTP de 6 dígitos (CSPRNG) enviado por correo, guardado solo como hash **HMAC-SHA256**, válido **60 segundos**, de un solo uso y anulado al 3° intento fallido (reenvío con enfriamiento de 20 s). Además: rate limiting anti fuerza bruta (5 intentos / 5 min), cierre de sesión seguro por `POST + CSRF` con pre-despertar anti cold-start, protección anti Open Redirect y tokens HMAC de recuperación (15 min). |
| **A09 — Registro y Monitoreo** | Bitácora estructurada de eventos de seguridad (`sensice.security`) con redacción automática de códigos OTP de 6 dígitos en logs y auditoría de cambios de umbrales/atención de incidentes. |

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
# Editar .env con MONGODB_URI, DJANGO_SECRET_KEY y credenciales de correo (Webhook HTTPS o SMTP)

# 4. Inicializar colecciones, índices y datos semilla (idempotente)
python manage.py seed_sensice --with-sample-data

# 5. Ejecutar las 57 pruebas automatizadas (funcionales, OWASP y rendimiento PC-REND-01)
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
python scripts/test_iot_client.py --api-key "<API_KEY_DEL_EQUIPO>" --scenario config
```

---

## Despliegue en Producción (Render)

El repositorio incluye [render.yaml](render.yaml) y [Dockerfile](Dockerfile) listos para despliegue con HTTPS automático, Gunicorn y WhiteNoise:

- **Build Command:** `pip install -r requirements.txt && python manage.py collectstatic --noinput`
- **Start Command:** `gunicorn config.wsgi:application --bind 0.0.0.0:$PORT --workers 2 --threads 4 --timeout 60 --access-logfile - --error-logfile -`
- **Health Check Path:** `/api/v1/health/`
- **Variables privadas a configurar en Render:** `DJANGO_SECRET_KEY`, `MONGODB_URI`, `EMAIL_WEBHOOK_URL`, `EMAIL_WEBHOOK_SECRET`, `DJANGO_ALLOWED_HOSTS` y `DJANGO_CSRF_TRUSTED_ORIGINS`.
