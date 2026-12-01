from .base import *

DEBUG = True
ALLOWED_HOSTS = ["*"]
CORS_ALLOW_ALL_ORIGINS = True

SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = True

# INSTALLED_APPS += ["debug_toolbar"]
# MIDDLEWARE += ["debug_toolbar.middleware.DebugToolbarMiddleware"]
# INTERNAL_IPS = ["127.0.0.1"]

# Email en console en dev
EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"

# `runserver` sert aussi les WebSockets (suivi GPS) : plus besoin de lancer daphne
INSTALLED_APPS = ["daphne", *INSTALLED_APPS]

# Redis facultatif en local : cache (limites de débit) et WebSockets en mémoire.
# LOCAL_USE_REDIS=1 dans le .env pour utiliser un Redis qui tourne vraiment.
if not env.bool("LOCAL_USE_REDIS", default=False):
    CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
    CHANNEL_LAYERS = {"default": {"BACKEND": "channels.layers.InMemoryChannelLayer"}}
