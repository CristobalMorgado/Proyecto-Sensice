# ==============================================================================
# SensIce — Imagen de Producción Endurecida (Usuario no-root · OWASP A05)
# ==============================================================================
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DJANGO_ENV=production \
    DJANGO_SETTINGS_MODULE=config.settings.production \
    PORT=8000

WORKDIR /app

# Instalar dependencias Python
COPY requirements.txt /app/
RUN pip install --upgrade pip && pip install -r requirements.txt

# Copiar código fuente (excluyendo .env, venv, logs y tests vía .dockerignore)
COPY . /app/

# Recopilar estáticos comprimidos con WhiteNoise usando una clave temporal solo para build
RUN DJANGO_ENV=development \
    DJANGO_SETTINGS_MODULE=config.settings.development \
    DJANGO_SECRET_KEY=build-only-placeholder-key-not-used-at-runtime-0123456789 \
    python manage.py collectstatic --noinput

# Crear usuario sin privilegios y otorgar permisos estrictos al directorio de trabajo
RUN addgroup --system sensice && adduser --system --ingroup sensice sensice \
    && mkdir -p /app/logs \
    && chown -R sensice:sensice /app

USER sensice

EXPOSE 8000

CMD ["sh", "-c", "gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 2 --threads 4 --timeout 60 --access-logfile - --error-logfile -"]
