"""
Expiration des demandes restées sans preneur : au-delà de
PENDING_EXPIRY_MINUTES, une livraison ou une course « en attente » est
annulée et le client est prévenu.

Pas de tâche planifiée nécessaire : la vérification tourne au fil des
appels à l'API (au plus une fois toutes les 30 s). La commande
`manage.py expire_pending_requests` fait la même chose pour un cron.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from .models import (
    CancellationReason, InvalidTransition, RequestStatus, RideRequest, RideStatus, ServiceRequest,
)

logger = logging.getLogger(__name__)
LOCK_KEY = "ozk:expire-stale-requests"


def _notify(client, kind: str):
    from apps.notifications.models import NotificationType
    from apps.notifications.services import NotificationService
    noun = "coursier" if kind == "delivery" else "coursier ou chauffeur"
    try:
        NotificationService.send(
            client, NotificationType.SERVICE_CANCELLED,
            "Demande expirée",
            f"Aucun {noun} n'a accepté votre demande à temps. Vous pouvez la relancer.",
        )
    except Exception as exc:  # la notification ne doit pas bloquer l'expiration
        logger.warning("Notification d'expiration non envoyée : %s", exc)


def expire_stale_requests(force: bool = False) -> int:
    """Annule les demandes en attente trop anciennes ; renvoie leur nombre."""
    if not force and not cache.add(LOCK_KEY, 1, timeout=30):
        return 0  # déjà vérifié il y a moins de 30 s
    cutoff = timezone.now() - timedelta(minutes=settings.PENDING_EXPIRY_MINUTES)
    expired = 0
    for req in ServiceRequest.objects.filter(status=RequestStatus.PENDING, created_at__lt=cutoff).select_related("client"):
        try:
            req.cancel(reason=CancellationReason.EXPIRED)
        except InvalidTransition:
            continue  # acceptée entre-temps
        _notify(req.client, "delivery")
        expired += 1
    for ride in RideRequest.objects.filter(status=RideStatus.PENDING, created_at__lt=cutoff).select_related("client"):
        try:
            ride.cancel()
        except InvalidTransition:
            continue
        _notify(ride.client, "ride")
        expired += 1
    if expired:
        logger.info("%s demande(s) en attente expirée(s)", expired)
    return expired
