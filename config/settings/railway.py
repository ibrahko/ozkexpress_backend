"""
Réglages de production sur Railway.

Toute la configuration vient des variables du service dans l'interface de
Railway. Le serveur refuse de démarrer s'il manque une clé secrète ou Redis :
mieux vaut un déploiement en échec qu'un serveur qui tourne à moitié.

Pendant la construction de l'image (`DJANGO_BUILD_STEP=1`, seulement pour
collectstatic), ni clé ni Redis ne sont disponibles : ces contrôles sont sautés.
"""
import os
import sys
from urllib.parse import urlparse

from django.core.exceptions import ImproperlyConfigured

from .base import *  # noqa: F401,F403
from .base import REST_FRAMEWORK, LOGGING, DATABASES

DEBUG = False
BUILD_STEP = os.environ.get("DJANGO_BUILD_STEP") == "1"
HEALTHCHECK_HOST = "healthcheck.railway.app"

# ── Clé secrète : jamais la valeur par défaut de base.py ─────────────────
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", "")
if BUILD_STEP:
    SECRET_KEY = SECRET_KEY or "construction-de-l-image-uniquement"
elif len(SECRET_KEY) < 32 or SECRET_KEY == "change-me-in-production":
    raise ImproperlyConfigured("DJANGO_SECRET_KEY manquante ou trop courte (32 caractères minimum).")
SIMPLE_JWT["SIGNING_KEY"] = SECRET_KEY  # noqa: F405 — base.py l'a lue avant ce fichier

# ── Hôtes : ceux de la variable, plus le contrôle de santé de Railway ───
ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get("DJANGO_ALLOWED_HOSTS", ".up.railway.app").split(",")
    if h.strip()
]
if HEALTHCHECK_HOST not in ALLOWED_HOSTS:
    ALLOWED_HOSTS.append(HEALTHCHECK_HOST)

# ── HTTPS : Railway termine le TLS et transmet X-Forwarded-Proto ─────────
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SECURE_SSL_REDIRECT = True
SECURE_REDIRECT_EXEMPT = [r"^health/$"]  # le contrôle de santé arrive en HTTP
SECURE_HSTS_SECONDS = int(os.environ.get("SECURE_HSTS_SECONDS", str(30 * 24 * 3600)))
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# CORS : l'app mobile n'en a pas besoin ; seules les origines listées dans
# CORS_ALLOWED_ORIGINS (base.py) sont acceptées.
CORS_ALLOW_ALL_ORIGINS = False

# ── Base de données (service PostGIS du projet Railway) ─────────────────
DATABASE_URL = os.environ.get("DATABASE_URL", "")
if DATABASE_URL:
    parsed = urlparse(DATABASE_URL)
    DATABASES["default"] = {
        "ENGINE": "django.contrib.gis.db.backends.postgis",
        "NAME": parsed.path.lstrip("/"),
        "USER": parsed.username,
        "PASSWORD": parsed.password,
        "HOST": parsed.hostname,
        "PORT": str(parsed.port or 5432),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        "OPTIONS": {"sslmode": os.environ.get("DATABASE_SSLMODE", "require")},
    }

# ── Redis obligatoire : cache partagé, limites de débit, WebSockets ─────
REDIS_URL = os.environ.get("REDIS_URL", "")
if not BUILD_STEP:
    if not REDIS_URL:
        raise ImproperlyConfigured("REDIS_URL manquante : ajoute la référence ${{Redis.REDIS_URL}}.")
    try:
        import redis as _redis

        _redis.from_url(REDIS_URL, socket_connect_timeout=3).ping()
    except Exception as exc:
        raise ImproperlyConfigured(f"Redis injoignable ({exc.__class__.__name__}).") from None

CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": REDIS_URL or "redis://localhost:6379/0",
        "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"},
        "KEY_PREFIX": "motoexpress",
        "TIMEOUT": 300,
    }
}
CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_URL or "redis://localhost:6379/0"], "capacity": 1500, "expiry": 10},
    }
}

# ── Limites de débit de production ──────────────────────────────────────
# Les limites par adresse IP sont larges : au Mali, beaucoup d'abonnés mobiles
# sortent par la même adresse publique de l'opérateur. Les limites strictes
# sont celles par numéro (login_phone, otp_request_phone) et par compte.
REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"] = {
    **REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"],
    "anon": "2000/hour",
    "user": "5000/hour",
    "courier_location": "120/minute",
    "login": "30/minute",
    "otp_request": "30/minute",
    "otp_request_hour": "100/hour",
    "otp_verify": "30/minute",
}

# ── Fichiers statiques compressés et versionnés (WhiteNoise) ────────────
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

# ── Journaux : pas de niveau DEBUG en production ────────────────────────
LOGGING["loggers"]["apps"]["level"] = "INFO"

# OTP : en production, un SMS non envoyé est une erreur (jamais de code dans les logs)
OTP_ALLOW_SMS_FAILURE = os.environ.get("OTP_ALLOW_SMS_FAILURE", "0") == "1"

# ── Suivi des erreurs (Sentry) : actif seulement si SENTRY_DSN est défini ─
SENTRY_DSN = os.environ.get("SENTRY_DSN", "")
if SENTRY_DSN and not BUILD_STEP and "test" not in sys.argv[1:2]:
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[DjangoIntegration()],
        environment=os.environ.get("SENTRY_ENVIRONMENT", "production"),
        traces_sample_rate=float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0")),
        # Données personnelles : valeur par défaut du SDK 2.x (aucune envoyée)
    )
