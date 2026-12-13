"""
Plafond global d'envois de codes OTP, pour tout le service.

Les limites par adresse IP et par numéro n'arrêtent pas un robot qui demande
des codes pour des centaines de numéros différents depuis plusieurs adresses :
chaque code est un SMS facturé. Au-delà de OTP_GLOBAL_HOURLY_LIMIT envois dans
l'heure, les demandes sont refusées jusqu'à l'heure suivante.
"""
import logging

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

logger = logging.getLogger(__name__)


def allow_otp_sms() -> bool:
    """Compte un envoi dans l'heure en cours ; False une fois le plafond atteint."""
    limit = settings.OTP_GLOBAL_HOURLY_LIMIT
    if not limit:
        return True
    key = f"ozk:otp:sent:{timezone.now():%Y%m%d%H}"
    cache.add(key, 0, timeout=3600)
    try:
        count = cache.incr(key)
    except ValueError:  # clé expirée entre add et incr
        cache.set(key, 1, timeout=3600)
        count = 1
    if count == limit + 1:  # une seule alerte par heure (journaux et Sentry)
        logger.error("Plafond de codes OTP atteint : %s envois cette heure, demandes suspendues.", limit)
    return count <= limit
