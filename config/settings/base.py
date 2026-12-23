import os
import sys
from pathlib import Path
from datetime import timedelta
import environ

BASE_DIR = Path(__file__).resolve().parent.parent.parent
APPS_DIR = BASE_DIR / "apps"

# Chemins GDAL/GEOS : uniquement sous Windows (dev local avec OSGeo4W).
# Sous Linux (Docker/Railway), les libs installées par apt sont trouvées automatiquement.
if os.name == "nt":
    _gdal = os.environ.get("GDAL_LIBRARY_PATH", r"C:\OSGeo4W\bin\gdal313.dll")
    _geos = os.environ.get("GEOS_LIBRARY_PATH", r"C:\OSGeo4W\bin\geos_c.dll")
    if os.path.exists(_gdal):
        GDAL_LIBRARY_PATH = _gdal
    if os.path.exists(_geos):
        GEOS_LIBRARY_PATH = _geos

env = environ.Env(DEBUG=(bool, False))
# Le .env (local uniquement : jamais versionné ni déployé) est lu s'il existe.
# Avant, il fallait DJANGO_READ_DOT_ENV_FILE dans l'environnement du terminal :
# la mettre dans le .env lui-même ne suffisait pas, et le serveur ignorait le fichier.
# Les variables déjà définies (Railway, terminal) restent prioritaires.
READ_DOT_ENV_FILE = env.bool("DJANGO_READ_DOT_ENV_FILE", default=False) or (BASE_DIR / ".env").is_file()
if READ_DOT_ENV_FILE:
    env.read_env(str(BASE_DIR / ".env"))

SECRET_KEY = env("DJANGO_SECRET_KEY", default="change-me-in-production")
DEBUG = env.bool("DJANGO_DEBUG", default=False)
ALLOWED_HOSTS = env.list("DJANGO_ALLOWED_HOSTS", default=[])

DJANGO_APPS = [
    # Back-office : le thème Unfold doit précéder django.contrib.admin
    "unfold",
    "unfold.contrib.filters",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.gis",
]

THIRD_PARTY_APPS = [
    "rest_framework",
    "rest_framework_simplejwt",
    "rest_framework_simplejwt.token_blacklist",
    "corsheaders",
    "drf_spectacular",
    "django_filters",
    "channels",
    "channels_redis",
    "django_celery_beat",
    "django_celery_results",
    "cloudinary",
    "cloudinary_storage",
]

LOCAL_APPS = [
    "core",
    "apps.accounts",
    "apps.workforce",
    "apps.couriers",
    "apps.drivers",
    "apps.fleet",
    "apps.services",
    "apps.payments",
    "apps.tracking",
    "apps.disputes",
    "apps.notifications",
    "apps.analytics",
    "apps.backoffice",
    "apps.website",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS

MIDDLEWARE = [
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # Sert /static/ en production (CSS/JS du back-office) sans serveur web dédié
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "core.middleware.request_id.RequestIDMiddleware",
    "core.middleware.logging.LoggingMiddleware",
    "core.middleware.timing.TimingMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
ASGI_APPLICATION = "config.asgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

_DATABASE_URL = env("DATABASE_URL", default=None)

if _DATABASE_URL:
    # Railway injecte DATABASE_URL automatiquement
    import dj_database_url
    DATABASES = {
        "default": dj_database_url.parse(
            _DATABASE_URL,
            engine="django.contrib.gis.db.backends.postgis",
            conn_max_age=env.int("POSTGRES_CONN_MAX_AGE", default=60),
        )
    }
    DATABASES["default"]["OPTIONS"] = {"connect_timeout": 10}
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.contrib.gis.db.backends.postgis",
            "NAME": env("POSTGRES_DB", default="motoexpress"),
            "USER": env("POSTGRES_USER", default="motoexpress"),
            "PASSWORD": env("POSTGRES_PASSWORD", default="dev_pusko"),
            "HOST": env("POSTGRES_HOST", default="localhost"),
            "PORT": env("POSTGRES_PORT", default="5432"),
            "CONN_MAX_AGE": env.int("POSTGRES_CONN_MAX_AGE", default=60),
            "OPTIONS": {"connect_timeout": 10},
        }
    }

REDIS_URL = env("REDIS_URL", default="redis://localhost:6379/0")

CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": REDIS_URL,
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
        },
        "KEY_PREFIX": "motoexpress",
        "TIMEOUT": 300,
    }
}

CHANNEL_LAYERS = {
    "default": {
        "BACKEND": "channels_redis.core.RedisChannelLayer",
        "CONFIG": {"hosts": [REDIS_URL], "capacity": 1500, "expiry": 10},
    }
}

CELERY_BROKER_URL = env("CELERY_BROKER_URL", default=REDIS_URL)
CELERY_RESULT_BACKEND = env("CELERY_RESULT_BACKEND", default=REDIS_URL)
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = "UTC"
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60

AUTH_USER_MODEL = "accounts.User"

AUTHENTICATION_BACKENDS = [
    "django.contrib.auth.backends.ModelBackend",
]

SIMPLE_JWT = {
    "ACCESS_TOKEN_LIFETIME": timedelta(minutes=30),
    "REFRESH_TOKEN_LIFETIME": timedelta(days=7),
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": True,
    "ALGORITHM": "HS256",
    "SIGNING_KEY": SECRET_KEY,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "user_id",
}

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [
        "rest_framework_simplejwt.authentication.JWTAuthentication",
    ],
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.IsAuthenticated",
    ],
    "DEFAULT_PAGINATION_CLASS": "core.pagination.StandardResultsSetPagination",
    "DEFAULT_FILTER_BACKENDS": [
        "django_filters.rest_framework.DjangoFilterBackend",
        "rest_framework.filters.SearchFilter",
        "rest_framework.filters.OrderingFilter",
    ],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": [
        "rest_framework.parsers.JSONParser",
        "rest_framework.parsers.MultiPartParser",
        "rest_framework.parsers.FormParser",
    ],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "DEFAULT_THROTTLE_CLASSES": [
        "rest_framework.throttling.AnonRateThrottle",
        "rest_framework.throttling.UserRateThrottle",
    ],
    "DEFAULT_THROTTLE_RATES": {
        "anon": "100/hour",
        "user": "1000/hour",
        "courier_location": "60/minute",
        "otp_verify": "5/minute",
        "otp_request_phone": "5/hour",
        "login": "5/minute",
        "login_phone": "10/hour",
        "otp_request": "3/minute",
        "otp_request_hour": "20/hour",
        "payment_initiate": "10/minute",
        "service_create": "20/minute",
        "document_upload": "30/hour",
    },
    "PAGE_SIZE": 20,
    "EXCEPTION_HANDLER": "core.exceptions.custom_exception_handler",
}

SPECTACULAR_SETTINGS = {
    "TITLE": "OzkExpress API",
    "DESCRIPTION": "API de livraison express par moto-taxi",
    "VERSION": "1.0.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

CORS_ALLOWED_ORIGINS = env.list("CORS_ALLOWED_ORIGINS", default=[])
CORS_ALLOW_CREDENTIALS = True

# Cloudinary (photos et documents). Une valeur collée avec des espaces ou des
# guillemets autour fausse la signature (« Invalid Signature ») : on les retire.
def _clean(value: str) -> str:
    return value.strip().strip("\"'").strip()


def _from_cloudinary_url(url: str):
    """CLOUDINARY_URL = cloudinary://<API_KEY>:<API_SECRET>@<CLOUD_NAME> → (nom, clé, secret)."""
    from urllib.parse import unquote, urlsplit
    parts = urlsplit(url)
    cloud = parts.netloc.rpartition("@")[2]  # sans mise en minuscules
    return cloud, unquote(parts.username or ""), unquote(parts.password or "")


# CLOUDINARY_URL (copiée telle quelle depuis Cloudinary) prime sur les 3 variables séparées
CLOUDINARY_URL = _clean(env("CLOUDINARY_URL", default=""))
if CLOUDINARY_URL.upper().startswith("CLOUDINARY_URL="):  # ligne copiée en entier depuis Cloudinary
    CLOUDINARY_URL = _clean(CLOUDINARY_URL.split("=", 1)[1])
if CLOUDINARY_URL and not CLOUDINARY_URL.startswith("cloudinary://"):
    sys.stderr.write("CLOUDINARY_URL ignorée : elle doit commencer par cloudinary://\n")
    CLOUDINARY_URL = ""
# La bibliothèque Cloudinary relit cette variable à son chargement et arrête le
# serveur si elle est mal formée : on lui donne la valeur nettoyée (ou rien).
if CLOUDINARY_URL:
    os.environ["CLOUDINARY_URL"] = CLOUDINARY_URL
else:
    os.environ.pop("CLOUDINARY_URL", None)
if CLOUDINARY_URL:
    CLOUDINARY_CLOUD_NAME, CLOUDINARY_API_KEY, CLOUDINARY_API_SECRET = _from_cloudinary_url(CLOUDINARY_URL)
else:
    CLOUDINARY_CLOUD_NAME = _clean(env("CLOUDINARY_CLOUD_NAME", default=""))
    CLOUDINARY_API_KEY = _clean(env("CLOUDINARY_API_KEY", default=""))
    CLOUDINARY_API_SECRET = _clean(env("CLOUDINARY_API_SECRET", default=""))
if CLOUDINARY_CLOUD_NAME:
    DEFAULT_FILE_STORAGE = "cloudinary_storage.storage.MediaCloudinaryStorage"
    CLOUDINARY_STORAGE = {  # valeurs nettoyées, prioritaires sur les variables brutes
        "CLOUD_NAME": CLOUDINARY_CLOUD_NAME,
        "API_KEY": CLOUDINARY_API_KEY,
        "API_SECRET": CLOUDINARY_API_SECRET,
    }

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"] if (BASE_DIR / "static").exists() else []
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"

LANGUAGE_CODE = "fr-fr"
TIME_ZONE = "UTC"
USE_I18N = True
# Traductions propres au projet (ex. textes du thème Unfold, voir compile_backoffice_locale)
LOCALE_PATHS = [BASE_DIR / "locale"]
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Twilio
TWILIO_ACCOUNT_SID = env("TWILIO_ACCOUNT_SID", default="")
TWILIO_AUTH_TOKEN = env("TWILIO_AUTH_TOKEN", default="")
TWILIO_PHONE_NUMBER = env("TWILIO_PHONE_NUMBER", default="")

# Twilio WhatsApp (OTP) — canal moins cher que le SMS.
# TWILIO_WHATSAPP_NUMBER : numéro expéditeur au format "whatsapp:+14155238886"
# TWILIO_WHATSAPP_CONTENT_SID : SID du template "Authentication" approuvé par Meta
#   (variable {{1}} = code OTP ; bouton "Copy code" géré automatiquement par Meta)
TWILIO_WHATSAPP_NUMBER = env("TWILIO_WHATSAPP_NUMBER", default="")
TWILIO_WHATSAPP_CONTENT_SID = env("TWILIO_WHATSAPP_CONTENT_SID", default="")

# Numéros acceptés : normalisés en E.164, pays desservis uniquement (codes ISO).
PHONE_DEFAULT_REGION = env("PHONE_DEFAULT_REGION", default="ML")
PHONE_ALLOWED_REGIONS = env.list("PHONE_ALLOWED_REGIONS", default=["ML"])

# Canal principal de l'OTP : "swiftsms" (API HTTP SwiftSMSPro, sender ID local),
# "whatsapp" ou "sms" (Twilio). Twilio, s'il est configuré, sert de secours.
OTP_CHANNEL = env("OTP_CHANNEL", default="swiftsms")
# Plafond d'envois de codes par heure pour tout le service (0 = sans plafond) :
# un robot qui demande des codes pour des centaines de numéros ne peut pas
# vider le crédit SMS.
OTP_GLOBAL_HOURLY_LIMIT = env.int("OTP_GLOBAL_HOURLY_LIMIT", default=300)
# Comptes d'examen Google Play (core/review_access.py) : numéros, séparés par
# des virgules, qui se connectent avec le code fixe OTP_REVIEW_CODE (6 chiffres)
# sans SMS. Leurs demandes restent entre comptes d'examen. Vide = désactivé.
OTP_REVIEW_PHONES = env.list("OTP_REVIEW_PHONES", default=[])
OTP_REVIEW_CODE = env("OTP_REVIEW_CODE", default="")

# SwiftSMSPro (API HTTP) — page « API Keys » du portail sms.swiftsmspro.com.
# Les trois identifiants sont sensibles à la casse. Vérifier le compte sans
# envoyer de SMS : `python manage.py swiftsms_check`.
SWIFTSMS_API_URL = env("SWIFTSMS_API_URL", default="https://sms.swiftsmspro.com")
SWIFTSMS_API_USER = env("SWIFTSMS_API_USER", default="").strip()
SWIFTSMS_API_KEY = env("SWIFTSMS_API_KEY", default="").strip()
SWIFTSMS_USER_ID = env("SWIFTSMS_USER_ID", default="").strip()
# Nom d'expéditeur approuvé, à l'identique (« OZK EXPRESS ») ; guillemets tolérés
SWIFTSMS_SENDER_ID = env("SWIFTSMS_SENDER_ID", default="").strip().strip("\"'")
SWIFTSMS_TIMEOUT = env.int("SWIFTSMS_TIMEOUT", default=10)

# Moyens de paiement proposés aux clients. N'ajouter un moyen (orange_money,
# wave, stripe) que lorsque son paiement est branché de bout en bout dans l'app.
PAYMENT_METHODS_ENABLED = env.list("PAYMENT_METHODS_ENABLED", default=["cash", "momo_courier"])

# Plafond des commissions dues par un travailleur (paiements reçus en direct, F CFA).
# Au-delà, il ne peut plus se mettre en ligne ni accepter de course avant de régler.
COMMISSION_DEBT_LIMIT = env.int("COMMISSION_DEBT_LIMIT", default=5000)

# Documents des coursiers et chauffeurs : rappel N jours avant l'expiration
# (permis, assurance, vignette, visite technique) et taille maximale d'une photo
DOCUMENT_EXPIRY_REMINDER_DAYS = env.int("DOCUMENT_EXPIRY_REMINDER_DAYS", default=15)
DOCUMENT_MAX_UPLOAD_MB = env.int("DOCUMENT_MAX_UPLOAD_MB", default=8)

# Site public (accueil, téléchargement, pages légales, suppression de compte).
# Tant que APP_PLAY_STORE_URL est vide, le bouton Android télécharge l'APK.
APP_ANDROID_APK_URL = env("APP_ANDROID_APK_URL", default="")
APP_ANDROID_VERSION = env("APP_ANDROID_VERSION", default="")
APP_ANDROID_APK_SIZE_MB = env("APP_ANDROID_APK_SIZE_MB", default="")
APP_PLAY_STORE_URL = env("APP_PLAY_STORE_URL", default="")
APP_IOS_URL = env("APP_IOS_URL", default="")
SITE_LEGAL_NAME = env("SITE_LEGAL_NAME", default="OZK Express")
SITE_LEGAL_ADDRESS = env("SITE_LEGAL_ADDRESS", default="Bamako, Mali")
SITE_CONTACT_EMAIL = env("SITE_CONTACT_EMAIL", default="")
SITE_CONTACT_PHONE = env("SITE_CONTACT_PHONE", default="")
SITE_WHATSAPP_NUMBER = env("SITE_WHATSAPP_NUMBER", default="")
# Notifications push par le service d'Expo ; jeton d'accès facultatif
# (expo.dev > Access tokens) pour que seul notre serveur puisse envoyer
EXPO_ACCESS_TOKEN = env("EXPO_ACCESS_TOKEN", default="")
# Délai annoncé pour traiter une demande de suppression de compte
ACCOUNT_DELETION_DAYS = env.int("ACCOUNT_DELETION_DAYS", default=30)

# Rayon maximum (km) de la carte « coursiers à proximité » côté client
NEARBY_MAX_RADIUS_KM = env.float("NEARBY_MAX_RADIUS_KM", default=10.0)
# Au-delà, un coursier sans nouvelle position n'apparaît plus sur cette carte
# (l'app envoie sa position au moins une fois par minute quand il est en ligne)
NEARBY_LOCATION_MAX_AGE_MINUTES = env.int("NEARBY_LOCATION_MAX_AGE_MINUTES", default=5)
# Intervalle minimal (secondes) entre deux positions reçues par WebSocket d'un
# même coursier : les positions plus rapprochées sont ignorées.
WS_LOCATION_MIN_INTERVAL = env.float("WS_LOCATION_MIN_INTERVAL", default=2.0)
# Une demande sans coursier ni chauffeur est annulée au-delà (client prévenu)
PENDING_EXPIRY_MINUTES = env.int("PENDING_EXPIRY_MINUTES", default=15)

# Stripe
STRIPE_SECRET_KEY = env("STRIPE_SECRET_KEY", default="")
STRIPE_PUBLISHABLE_KEY = env("STRIPE_PUBLISHABLE_KEY", default="")
STRIPE_WEBHOOK_SECRET = env("STRIPE_WEBHOOK_SECRET", default="")

# Orange Money
ORANGE_MONEY_API_URL = env("ORANGE_MONEY_API_URL", default="https://api.orange.com")
ORANGE_MONEY_CLIENT_ID = env("ORANGE_MONEY_CLIENT_ID", default="")
ORANGE_MONEY_CLIENT_SECRET = env("ORANGE_MONEY_CLIENT_SECRET", default="")

# Wave
WAVE_API_URL = env("WAVE_API_URL", default="https://api.wave.com/v1")
WAVE_API_KEY = env("WAVE_API_KEY", default="")
# Secret de signature des webhooks (tableau de bord Wave Business → Webhooks)
WAVE_WEBHOOK_SECRET = env("WAVE_WEBHOOK_SECRET", default="")

# Google Maps
GOOGLE_MAPS_API_KEY = env("GOOGLE_MAPS_API_KEY", default="")

# App URL (pour les webhooks paiements)
APP_BASE_URL = env("APP_BASE_URL", default="http://localhost:8000")

LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {"format": "{levelname} {asctime} {module} {message}", "style": "{"},
    },
    "handlers": {
        "console": {"class": "logging.StreamHandler", "formatter": "verbose"},
    },
    "root": {"handlers": ["console"], "level": "INFO"},
    "loggers": {
        "django": {"handlers": ["console"], "level": "INFO", "propagate": False},
        "apps": {"handlers": ["console"], "level": "DEBUG", "propagate": False},
        # urllib3 écrit en DEBUG les URL appelées, clé API comprise pour les GET SwiftSMSPro
        "urllib3": {"handlers": ["console"], "level": "WARNING", "propagate": False},
    },
}

SECURE_BROWSER_XSS_FILTER = True
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# ─── Back-office (django-unfold) ─────────────────────────────────────────────
from django.templatetags.static import static  # noqa: E402
from django.urls import reverse_lazy  # noqa: E402


# Logo officiel s'il a été déposé dans static/backoffice/img/logo.png, sinon le monogramme SVG
_BRAND_ICON = (
    "backoffice/img/logo.png"
    if (BASE_DIR / "static" / "backoffice" / "img" / "logo.png").exists()
    else "backoffice/img/mark.svg"
)


def _nav(title, icon, url_name):
    return {"title": title, "icon": icon, "link": reverse_lazy(url_name)}


UNFOLD = {
    "SITE_TITLE": "OzkExpress",
    "SITE_HEADER": "OzkExpress",
    "SITE_SUBHEADER": "Back-office",
    "SITE_ICON": lambda request: static(_BRAND_ICON),
    "SITE_FAVICONS": [
        {"rel": "icon", "href": lambda request: static(_BRAND_ICON)},
    ],
    "ENVIRONMENT": "apps.backoffice.dashboard.environment_callback",
    "STYLES": [lambda request: static("backoffice/css/ozk.css")],
    "LOGIN": {"image": lambda request: static("backoffice/img/login.svg")},
    "SITE_URL": None,
    "SHOW_VIEW_ON_SITE": False,
    "DASHBOARD_CALLBACK": "apps.backoffice.dashboard.dashboard_callback",
    "COLORS": {
        # Bleu marine du logo OzkExpress (900 = #0F1F4D) : boutons, liens, menu actif.
        # Le jaune ambré du logo (#FBB61A) sert d'accent dans static/backoffice/css/ozk.css.
        "primary": {
            "50": "oklch(97% .012 266)",
            "100": "oklch(93.5% .025 266)",
            "200": "oklch(87% .050 266)",
            "300": "oklch(76% .085 266)",
            "400": "oklch(62% .120 266)",
            "500": "oklch(50% .140 266)",
            "600": "oklch(41% .130 266)",
            "700": "oklch(34% .115 266)",
            "800": "oklch(28.3% .100 266.7)",
            "900": "oklch(25.7% .088 265.9)",
            "950": "oklch(19% .065 266)",
        },
    },
    "SIDEBAR": {
        "show_search": True,
        "show_all_applications": False,
        "navigation": [
            {"items": [_nav("Tableau de bord", "dashboard", "admin:index")]},
            {
                "title": "Opérations",
                "separator": True,
                "items": [
                    _nav("Livraisons", "package_2", "admin:services_servicerequest_changelist"),
                    _nav("Courses", "local_taxi", "admin:services_riderequest_changelist"),
                    _nav("Litiges", "gavel", "admin:disputes_dispute_changelist"),
                    _nav("Locations de véhicules", "car_rental", "admin:fleet_vehiclerental_changelist"),
                ],
            },
            {
                "title": "Travailleurs",
                "separator": True,
                "items": [
                    _nav("Coursiers", "two_wheeler", "admin:couriers_courier_changelist"),
                    _nav("Chauffeurs", "directions_car", "admin:drivers_driver_changelist"),
                    _nav("Documents", "badge", "admin:workforce_workerdocument_changelist"),
                ],
            },
            {
                "title": "Argent",
                "separator": True,
                "items": [
                    _nav("Demandes de retrait", "account_balance", "admin:payments_withdrawalrequest_changelist"),
                    _nav("Portefeuilles", "wallet", "admin:payments_wallet_changelist"),
                    _nav("Règlements de commission", "price_check", "admin:payments_commissionsettlement_changelist"),
                    _nav("Transactions", "receipt_long", "admin:payments_transaction_changelist"),
                    _nav("Gains coursiers", "payments", "admin:couriers_courierearning_changelist"),
                    _nav("Gains chauffeurs", "payments", "admin:drivers_driverearning_changelist"),
                ],
            },
            {
                "title": "Tarifs & flotte",
                "separator": True,
                "items": [
                    _nav("Quartiers", "location_city", "admin:services_zone_changelist"),
                    _nav("Distances entre quartiers", "straighten", "admin:services_zonedistance_changelist"),
                    _nav("Véhicules de la flotte", "garage", "admin:fleet_vehicle_changelist"),
                ],
            },
            {
                "title": "Comptes",
                "separator": True,
                "items": [
                    _nav("Utilisateurs", "group", "admin:accounts_user_changelist"),
                    _nav("Groupes & droits", "admin_panel_settings", "admin:auth_group_changelist"),
                ],
            },
        ],
    },
}
