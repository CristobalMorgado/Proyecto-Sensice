"""
Configuración base de SensIce (Monitoreo de Cadena de Frío).
Alineada con estándares OWASP Top 10 y buenas prácticas de desarrollo seguro.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".env")
LOGS_DIR = BASE_DIR / "logs"
LOGS_DIR.mkdir(parents=True, exist_ok=True)


def env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return int(raw.strip())


def env_list(name: str, default: list[str] | None = None) -> list[str]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return list(default or [])
    return [item.strip() for item in raw.split(",") if item.strip()]


SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "")
DEBUG = False
ALLOWED_HOSTS: list[str] = env_list("DJANGO_ALLOWED_HOSTS", ["127.0.0.1", "localhost"])
CSRF_TRUSTED_ORIGINS: list[str] = env_list(
    "DJANGO_CSRF_TRUSTED_ORIGINS",
    ["http://127.0.0.1:8000", "http://localhost:8000"],
)

# Aplicaciones mínimas necesarias (menor superficie de ataque — OWASP A05)
# Toda la persistencia de negocio opera en MongoDB Atlas (sensice_db, 5 colecciones).
INSTALLED_APPS = [
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "core.apps.CoreConfig",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "core.security.permissions.SensIceSessionUserMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.security.middleware.SecurityHeadersMiddleware",
]

ROOT_URLCONF = "config.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.messages.context_processors.messages",
                "core.context_processors.sensice_globals",
            ],
            # Auto-escapado HTML activo para mitigar XSS (OWASP A03)
            "autoescape": True,
        },
    },
]

WSGI_APPLICATION = "config.wsgi.application"

# Sin base relacional local; la persistencia oficial es MongoDB Atlas vía PyMongo.
DATABASES: dict[str, dict] = {}

# Sesiones firmadas criptográficamente (HMAC-SHA256) + revalidación viva contra MongoDB
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_NAME = "sensice_session"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 60 * 60 * 8  # 8 horas de turno clínico
SESSION_SAVE_EVERY_REQUEST = False

CSRF_COOKIE_NAME = "sensice_csrftoken"
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_HTTPONLY = False  # Requerido para lectura del token por fetch() en el mismo origen

# Hashing de contraseñas alineado con OWASP A02 (Argon2id preferente, PBKDF2 respaldo)
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.Argon2PasswordHasher",
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
]

# Internacionalización y zona horaria oficial de Chile
LANGUAGE_CODE = "es-cl"
TIME_ZONE = "America/Santiago"
USE_I18N = True
USE_TZ = True

# Archivos estáticos locales servidos con WhiteNoise (sin dependencia CDN runtime)
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
STATIC_ROOT.mkdir(parents=True, exist_ok=True)

# Cabeceras de seguridad Django
X_FRAME_OPTIONS = "DENY"
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"

# Django REST Framework — manejo seguro de excepciones sin exponer trazas internas
REST_FRAMEWORK = {
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "core.security.permissions.SensIceSessionAuthentication",
    ],
    "DEFAULT_RENDERER_CLASSES": [
        "rest_framework.renderers.JSONRenderer",
    ],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
    ],
    "EXCEPTION_HANDLER": "core.exceptions.sensice_exception_handler",
}

# Configuración centralizada de negocio, MongoDB Atlas y SMTP
SENSICE = {
    "CLINIC_NAME": os.getenv("SENSICE_CLINIC_NAME", "Clínica Veterinaria").strip(),
    "DEFAULT_EQUIPMENT_CODE": os.getenv("SENSICE_DEFAULT_EQUIPMENT_CODE", "VET_COOLER_01").strip(),
    "DEFAULT_EQUIPMENT_NAME": os.getenv(
        "SENSICE_DEFAULT_EQUIPMENT_NAME", "Refrigerador Principal de Vacunas"
    ).strip(),
    "DEFAULT_EQUIPMENT_LOCATION": os.getenv(
        "SENSICE_DEFAULT_EQUIPMENT_LOCATION", "Área de Refrigeración Clínica"
    ).strip(),
    "MONGODB_URI": os.getenv("MONGODB_URI", "").strip(),
    "MONGODB_DB_NAME": os.getenv("MONGODB_DB_NAME", "sensice_db").strip(),
    "SMTP_HOST": os.getenv("SMTP_HOST", "smtp.gmail.com").strip(),
    "SMTP_PORT": env_int("SMTP_PORT", 587),
    "SMTP_USE_TLS": env_bool("SMTP_USE_TLS", True),
    "SMTP_USER": os.getenv("SMTP_USER", "").strip(),
    "SMTP_PASSWORD": os.getenv("SMTP_PASSWORD", "").strip(),
    "SMTP_FROM_EMAIL": os.getenv("SMTP_FROM_EMAIL", "").strip(),
    "EMAIL_WEBHOOK_URL": os.getenv("EMAIL_WEBHOOK_URL", "").strip(),
    "EMAIL_WEBHOOK_SECRET": os.getenv("EMAIL_WEBHOOK_SECRET", "").strip(),
    "EMAIL_SENDER_NAME": os.getenv("EMAIL_SENDER_NAME", "SensIce Monitoreo").strip(),
    "RESEND_API_KEY": os.getenv("RESEND_API_KEY", "").strip(),
    "RESEND_FROM_EMAIL": os.getenv(
        "RESEND_FROM_EMAIL", "SensIce Monitoreo <onboarding@resend.dev>"
    ).strip(),
    "RESEND_API_URL": os.getenv("RESEND_API_URL", "https://api.resend.com/emails").strip(),
    "LOGIN_MAX_ATTEMPTS": 5,
    "LOGIN_LOCKOUT_SECONDS": 300,
    "PASSWORD_RESET_TOKEN_MAX_AGE": 900,  # 15 minutos
    "TWO_FACTOR_TTL_SECONDS": 60,  # 1 minuto estricto para ingresar el código de 6 dígitos
    "TWO_FACTOR_MAX_ATTEMPTS": 3,
    "TWO_FACTOR_RESEND_COOLDOWN_SECONDS": 20,
}

# Logging estructurado de seguridad y aplicación (OWASP A09)
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "structured": {
            "format": "[{asctime}] [{levelname}] [{name}] {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "structured",
        },
        "security_file": {
            "class": "logging.handlers.RotatingFileHandler",
            "filename": str(LOGS_DIR / "sensice_security.log"),
            "maxBytes": 2 * 1024 * 1024,
            "backupCount": 5,
            "encoding": "utf-8",
            "formatter": "structured",
        },
    },
    "loggers": {
        "sensice.security": {
            "handlers": ["console", "security_file"],
            "level": "INFO",
            "propagate": False,
        },
        "sensice.app": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
    },
}
