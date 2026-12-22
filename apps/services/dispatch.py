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

from core import review_access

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
            push_nearby_workers(self)


# Position récente exigée pour l'alerte push : plus large que la carte « à
# proximité », pour toucher le coursier resté en ligne l'app fermée.
PUSH_LOCATION_MAX_AGE_MINUTES = 30


def nearby_workers(request):
    """Travailleurs en ligne et libres, près du départ, qui peuvent recevoir un push."""
    from django.contrib.gis.measure import D
    from django.utils import timezone
    from apps.couriers.models import Courier
    from apps.drivers.models import Driver
    from apps.workforce.models import WorkerStatus

    model = Courier if request.dispatch_kind == "courier" else Driver
    # preferred_courier_id (colis, course à moto) ou preferred_driver_id (chauffeur)
    preferred = getattr(request, f"preferred_{request.dispatch_kind}_id", None)
    if preferred:  # mode direct : seul le travailleur choisi par le client
        workers = model.objects.filter(pk=preferred)
    else:
        radius = getattr(request, "broadcast_radius_km", None) or 5
        workers = model.objects.filter(
            last_location_update__gte=timezone.now() - timezone.timedelta(minutes=PUSH_LOCATION_MAX_AGE_MINUTES),
            last_known_location__distance_lte=(request.pickup_location, D(km=radius)),
        )
    workers = workers.filter(status=WorkerStatus.ONLINE, is_available=True,
                             user__push_token__startswith="Expo")
    workers = review_access.same_side(workers, request.client, field="user__phone")
    if getattr(request, "payment_method", None) == "momo_courier":
        workers = workers.filter(momo_verified_at__isnull=False).exclude(momo_phone="")
    return workers.select_related("user")


def push_nearby_workers(request) -> None:
    """Alerte par push (app fermée ou téléphone verrouillé) ; aucune donnée personnelle dans le texte."""
    from apps.notifications.push import CHANNEL_REQUESTS, message, send_push_on_commit
    try:
        workers = list(nearby_workers(request))
    except Exception:  # une alerte manquée ne doit jamais empêcher la création de la demande
        logger.exception("Recherche des travailleurs à alerter impossible")
        return
    is_ride = request.__class__.__name__ == "RideRequest"
    title = "Nouvelle course près de vous" if is_ride else "Nouvelle livraison près de vous"
    other = "coursier" if request.dispatch_kind == "courier" else "chauffeur"
    body = f"Ouvrez OzkExpress pour l'accepter avant un autre {other}."
    data = {"screen": "IncomingRequest", "kind": "ride" if is_ride else "delivery", "request_id": str(request.pk)}
    send_push_on_commit([message(w.user.push_token, title, body, data, CHANNEL_REQUESTS) for w in workers])
