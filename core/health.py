"""
Contrôle de santé pour Railway (`/health/`) : la base et le cache (Redis en
production) doivent répondre. Une vue Django simple, sans authentification ni
limite de débit, appelée en boucle pendant un déploiement.
"""
import logging

from django.core.cache import cache
from django.db import connection
from django.http import JsonResponse
from django.views.decorators.cache import never_cache

logger = logging.getLogger(__name__)


def _database() -> bool:
    with connection.cursor() as cursor:
        cursor.execute("SELECT 1")
        return cursor.fetchone() == (1,)


def _cache() -> bool:
    cache.set("ozk:health", "ok", 10)
    return cache.get("ozk:health") == "ok"


def _photos() -> str:
    """
    Cloudinary accepte-t-il nos identifiants ? Informatif : ne fait pas échouer
    le contrôle (un déploiement ne doit pas bloquer pour ça). Mis en cache 10 min.
    """
    from django.conf import settings
    if not getattr(settings, "CLOUDINARY_STORAGE", None):
        return "non configuré"
    state = cache.get("ozk:health:photos")
    if state is None:
        try:
            import cloudinary.api
            cloudinary.api.ping()
            state = "ok"
        except Exception as exc:
            logger.error("Contrôle de santé : Cloudinary refuse l'accès (%s)", exc.__class__.__name__)
            state = "erreur"
        cache.set("ozk:health:photos", state, 600)
    return state


@never_cache
def health_check(request):
    checks = {}
    for name, probe in (("database", _database), ("cache", _cache)):
        try:
            checks[name] = "ok" if probe() else "erreur"
        except Exception as exc:
            logger.error("Contrôle de santé : %s indisponible (%s)", name, exc.__class__.__name__)
            checks[name] = "erreur"
    healthy = all(value == "ok" for value in checks.values())
    try:
        checks["photos"] = _photos()
    except Exception:  # cache indisponible : déjà signalé plus haut
        checks["photos"] = "inconnu"
    return JsonResponse({"status": "ok" if healthy else "erreur", "service": "OzkExpress API", **checks},
                        status=200 if healthy else 503)
