"""
Moyens de paiement réellement proposés aux clients.

Un moyen n'est ouvert que lorsque son paiement est branché de bout en bout
(initiation depuis l'app + webhook signé). Réglage : PAYMENT_METHODS_ENABLED,
par défaut espèces uniquement.
"""
from django.conf import settings

from apps.services.models import PaymentMethod


def enabled_methods() -> list:
    enabled = set(getattr(settings, "PAYMENT_METHODS_ENABLED", [PaymentMethod.CASH]))
    return [m for m in PaymentMethod if m.value in enabled]


def is_enabled(method: str) -> bool:
    return method in {m.value for m in enabled_methods()}
