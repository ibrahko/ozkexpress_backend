FROM python:3.11-slim as base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential libpq-dev gdal-bin libgdal-dev \
    libgeos-dev libproj-dev curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# ── Development ────────────────────────────────────────────────────
FROM base as development

COPY requirements/ requirements/
RUN pip install -r requirements/local.txt

COPY . .
EXPOSE 8000
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]

# ── Production ─────────────────────────────────────────────────────
FROM base as production

# production.txt référence "-r base.txt" : copier tout le dossier requirements/
COPY requirements/ requirements/
RUN pip install -r requirements/production.txt

# Réglages de production par défaut : sans cette variable, Django démarrerait
# en mode développement. La variable du service Railway reste prioritaire.
ENV DJANGO_SETTINGS_MODULE=config.settings.railway

COPY . .
# Fichiers statiques compressés et versionnés une fois pour toutes, à la construction
# (ni clé secrète ni Redis à ce stade : DJANGO_BUILD_STEP saute ces contrôles)
RUN DJANGO_BUILD_STEP=1 python manage.py collectstatic --noinput

RUN useradd -m -u 1000 appuser && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000
# PostGIS, migrations, puis serveur ASGI (le contrôle de santé est réglé dans Railway)
CMD ["bash", "start.sh"]
