"""
Limites de débit de production pour les tests : config/settings/local.py les
relâche pour les essais manuels, mais les tests doivent vérifier les vraies.
"""
from unittest import mock

from rest_framework.throttling import SimpleRateThrottle

from config.settings import base


def production_rates():
    """Décorateur de classe ou de test : taux de base.py (ceux de la production)."""
    return mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, base.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"])
