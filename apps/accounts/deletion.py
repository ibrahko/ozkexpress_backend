"""
Suppression de compte.

`request_deletion` enregistre la demande (site ou app). `delete_account`, lancé
par le back-office, efface les données personnelles et désactive le compte :
le numéro est libéré, la connexion devient impossible (jetons refusés pour un
compte inactif), les documents et la photo sont supprimés.

L'historique des livraisons, courses, paiements et gains est conservé pour les
obligations comptables, rattaché au compte anonymisé.
"""
import logging
import uuid

from django.db import transaction
from django.utils import timezone

from core.exceptions import BusinessLogicError

from .models import AccountDeletionRequest, OTPCode

logger = logging.getLogger(__name__)
OPEN_STATUSES = ("pending", "accepted", "pickup", "driver_arriving", "in_progress")


def request_deletion(user, source: str, reason: str = "") -> AccountDeletionRequest:
    """Une seule demande à traiter par compte : la suivante met à jour la raison."""
    pending = user.deletion_requests.filter(status=AccountDeletionRequest.Status.PENDING).first()
    if pending:
        if reason:
            pending.reason = reason
            pending.save(update_fields=["reason"])
        return pending
    return AccountDeletionRequest.objects.create(user=user, phone=user.phone, source=source, reason=reason)


def _open_jobs(user) -> bool:
    if user.service_requests.filter(status__in=OPEN_STATUSES).exists():
        return True
    if user.ride_requests.filter(status__in=OPEN_STATUSES).exists():
        return True
    worker = getattr(user, "courier_profile", None) or getattr(user, "driver_profile", None)
    return worker is not None and worker.active_job() is not None


def _delete_file(field):
    if field:
        try:
            field.delete(save=False)
        except Exception:  # fichier déjà absent du stockage
            logger.warning("Fichier introuvable à la suppression du compte : %s", field.name)


def _wipe_worker(worker):
    from apps.workforce.models import WorkerStatus
    for doc in worker.documents.all():
        _delete_file(doc.file)
        doc.delete()
    worker.status, worker.is_available = WorkerStatus.SUSPENDED, False
    worker.momo_provider, worker.momo_phone, worker.momo_verified_at = "", "", None
    worker.save()


@transaction.atomic
def delete_account(user, admin_user=None):
    """Efface les données personnelles du compte. BusinessLogicError si une commande est en cours."""
    if _open_jobs(user):
        raise BusinessLogicError("Une livraison ou une course est en cours ou en attente : réessayez après.")
    phone = user.phone
    for profile in ("courier_profile", "driver_profile"):
        worker = getattr(user, profile, None)
        if worker is not None:
            _wipe_worker(worker)
    _delete_file(user.avatar)
    user.notifications.all().delete()
    OTPCode.objects.filter(phone=phone).delete()
    from apps.couriers.models import FavoriteCourier
    FavoriteCourier.objects.filter(client=user).delete()

    user.phone = f"supprime-{uuid.uuid4().hex[:11]}"
    user.first_name, user.last_name = "Compte", "supprimé"
    user.email, user.avatar, user.push_token = None, None, None
    user.is_active = False
    user.set_unusable_password()
    user.save()
    user.deletion_requests.filter(status=AccountDeletionRequest.Status.PENDING).update(
        status=AccountDeletionRequest.Status.DONE, processed_at=timezone.now(), processed_by=admin_user,
    )
    logger.info("Compte %s supprimé (données personnelles effacées)", user.pk)
