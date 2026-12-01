"""
Alerte en direct des coursiers et chauffeurs connectés : dès qu'une demande
apparaît ou disparaît (créée, acceptée, annulée), leur app recharge sa liste
sans attendre le rafraîchissement automatique.

Le message ne contient aucune donnée : chaque app redemande
/services/available/ (ou /rides/available/), qui applique les règles
habituelles (rayon, attribution directe, Mobile Money vérifié).
"""
import logging

from django.db import transaction

logger = logging.getLogger(__name__)

DISPATCH_KINDS = ("courier", "driver")


def dispatch_group(kind: str) -> str:
    """Groupe WebSocket des coursiers (« courier ») ou chauffeurs (« driver ») connectés."""
    return f"dispatch_{kind}"


def announce(kind: str) -> None:
    """Prévient les travailleurs connectés, une fois la transaction validée."""
    def send():
        try:
            from asgiref.sync import async_to_sync
            from channels.layers import get_channel_layer
            async_to_sync(get_channel_layer().group_send)(
                dispatch_group(kind), {"type": "requests.changed"},
            )
        except Exception as exc:  # Redis indisponible : le rafraîchissement automatique prend le relais
            logger.warning("Alerte %s non envoyée : %s", kind, exc)

    transaction.on_commit(send)


class AnnouncesToWorkers:
    """Mixin de modèle : une nouvelle demande en attente est annoncée aux travailleurs."""
    DISPATCH_KIND = ""

    @property
    def dispatch_kind(self) -> str:
        """Qui reçoit cette demande : « courier » ou « driver »."""
        return self.DISPATCH_KIND

    def save(self, *args, **kwargs):
        created = self._state.adding
        super().save(*args, **kwargs)
        if created and self.status == "pending":
            announce(self.dispatch_kind)
