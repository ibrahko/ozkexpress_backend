"""
Settings pour le déploiement Railway (test/staging).
Railway gère SSL au niveau du load balancer, donc on désactive SECURE_SSL_REDIRECT.
"""
import os
import sys
from urllib.parse import urlparse
from .base import *

DEBUG = False

# Hôtes autorisés : domaine(s) Railway via env, séparés par des virgules.
# Fallback sur les domaines Railway génériques (évite le "*" trop permissif).
ALLOWED_HOSTS = [
    h.strip()
    for h in os.environ.get(
        "DJANGO_ALLOWED_HOSTS", ".railway.app,.up.railway.app,localhost,127.0.0.1"
    ).split(",")
    if h.strip()
]

# CORS : autoriser l'app mobile (Expo)
CORS_ALLOW_ALL_ORIGINS = True

# SSL géré par Railway, pas par Django
SECURE_SSL_REDIRECT = False
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True

# Base de données via DATABASE_URL (Supabase / Railway Postgres)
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
        "OPTIONS": {
            "sslmode": "require",  # Supabase exige SSL
        },
    }

# Redis — fallback mémoire si URL non disponible OU injoignable (suffisant pour tester)
_REDIS_URL = os.environ.get("REDIS_URL", "")
_redis_ok = False
if _REDIS_URL and "localhost" not in _REDIS_URL:
    try:
        import redis as _redis_mod
        _redis_mod.from_url(_REDIS_URL, socket_connect_timeout=2).ping()
        _redis_ok = True
    except Exception:
        print(f"[settings.railway] Redis injoignable ({_REDIS_URL.split('@')[-1]}) — repli cache mémoire.")

if _redis_ok:
    CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": _REDIS_URL,
            "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient"},
            "KEY_PREFIX": "motoexpress",
            "TIMEOUT": 300,
        }
    }
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels_redis.core.RedisChannelLayer",
            "CONFIG": {"hosts": [_REDIS_URL], "capacity": 1500, "expiry": 10},
        }
    }
    CELERY_BROKER_URL = _REDIS_URL
    CELERY_RESULT_BACKEND = _REDIS_URL
else:
    # Cache mémoire locale — pas de Redis requis pour tester
    CACHES = {
        "default": {
            "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
            "LOCATION": "motoexpress-test",
        }
    }
    CHANNEL_LAYERS = {
        "default": {
            "BACKEND": "channels.layers.InMemoryChannelLayer",
        }
    }

# Throttling : pas de limite globale en test, mais on GARDE les taux des scopes —
# les vues OTP/paiement/GPS référencent explicitement ces scopes et exigent un taux
# (sinon ImproperlyConfigured "No default throttle rate set"). Le cache locmem suffit.
REST_FRAMEWORK["DEFAULT_THROTTLE_CLASSES"] = []
REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"] = {
    "anon": "1000/hour",
    "user": "10000/hour",
    "courier_location": "120/minute",
    "otp_verify": "20/minute",
    "otp_request_phone": "10/hour",
    "login": "10/minute",
    "login_phone": "20/hour",
    "otp_request": "10/minute",
    "payment_initiate": "30/minute",
    "service_create": "60/minute",
}

# Mode test (trial Twilio : seuls les numéros vérifiés reçoivent les SMS).
# Activé avec OTP_ALLOW_SMS_FAILURE=1, un envoi raté est accepté et le code est
# écrit dans les logs Railway. Désactivé par défaut : jamais en production.
OTP_ALLOW_SMS_FAILURE = os.environ.get("OTP_ALLOW_SMS_FAILURE", "0") == "1"

# Sécurité
SECRET_KEY = os.environ.get("DJANGO_SECRET_KEY", SECRET_KEY)

# Suivi des erreurs (Sentry) : actif seulement si SENTRY_DSN est défini.
# Aucune donnée personnelle envoyée (réglage par défaut du SDK).
SENTRY_DSN = os.environ.get("SENTRY_DSN", "")
if SENTRY_DSN and "test" not in sys.argv[1:2]:  # jamais pendant `manage.py test`
    import sentry_sdk
    from sentry_sdk.integrations.django import DjangoIntegration

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=[DjangoIntegration()],
        environment=os.environ.get("SENTRY_ENVIRONMENT", "production"),
        traces_sample_rate=float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE", "0")),
        # Données personnelles : valeur par défaut du SDK 2.x (aucune envoyée)
    )
