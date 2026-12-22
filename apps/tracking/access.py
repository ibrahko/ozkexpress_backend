"""
Droits sur le suivi en temps réel d'une commande (livraison ou course).

- Suivre (recevoir les positions) : le client de la commande, le travailleur
  assigné ou le staff.
- Diffuser sa position pour une commande : uniquement le travailleur assigné,
  pendant que la commande est en cours.
"""
import uuid

from django.db.models import Q

from apps.services.models import RequestStatus, RideRequest, RideStatus, ServiceRequest

ACTIVE_DELIVERY = (RequestStatus.ACCEPTED, RequestStatus.PICKUP, RequestStatus.IN_PROGRESS)
ACTIVE_RIDE = (RideStatus.ACCEPTED, RideStatus.DRIVER_ARRIVING, RideStatus.IN_PROGRESS)


def parse_id(value):
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def can_follow(user, request_id) -> bool:
    pk = parse_id(request_id)
    if pk is None:
        return False
    if user.is_staff:
        return ServiceRequest.objects.filter(pk=pk).exists() or RideRequest.objects.filter(pk=pk).exists()
    return (
        ServiceRequest.objects.filter(pk=pk, client=user).exists()
        or ServiceRequest.objects.filter(pk=pk, courier__user=user).exists()
        or RideRequest.objects.filter(pk=pk, client=user).exists()
        or RideRequest.objects.filter(pk=pk, driver__user=user).exists()
        or RideRequest.objects.filter(pk=pk, courier__user=user).exists()  # course à moto
    )


def assigned_active_request(user, request_id=None):
    """
    (livraison, course) en cours dont `user` est le travailleur assigné ;
    (None, None) sinon. Sans `request_id` (ancienne version de l'app) : sa
    mission en cours, s'il en a une (une seule à la fois).
    """
    pk = None
    if request_id:
        pk = parse_id(request_id)
        if pk is None:
            return None, None
    mine = {"pk": pk} if pk else {}
    delivery = ServiceRequest.objects.filter(courier__user=user, status__in=ACTIVE_DELIVERY, **mine).first()
    if delivery:
        return delivery, None
    ride = RideRequest.objects.filter(
        Q(driver__user=user) | Q(courier__user=user), status__in=ACTIVE_RIDE, **mine,
    ).first()
    return None, ride
