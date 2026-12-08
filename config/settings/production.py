"""
Configuración endurecida para entorno de producción (Render / Docker / HTTPS).
Alineada con OWASP A02, A05 y A07.
"""

from .base import *  # noqa: F401, F403

DEBUG = False

if not SECRET_KEY or len(SECRET_KEY) < 32 or "cambia-esta-clave" in SECRET_KEY:
    raise RuntimeError(
        "DJANGO_SECRET_KEY debe configurarse con al menos 32 caracteres aleatorios en producción."
    )

if not ALLOWED_HOSTS:
    raise RuntimeError("DJANGO_ALLOWED_HOSTS es obligatorio en producción.")

# Detrás de proxy inverso HTTPS (Render / Nginx)
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True

# Cookies protegidas exclusivamente por HTTPS
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# HSTS (HTTP Strict Transport Security)
SECURE_HSTS_SECONDS = 31536000
SECURE_HSTS_INCLUDE_SUBDOMAINS = True
SECURE_HSTS_PRELOAD = True

# Almacenamiento estático comprimido y con caché de hashes (WhiteNoise)
STORAGES = {
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}
