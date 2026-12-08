"""
Documents des coursiers et chauffeurs : statut de chaque pièce exigée,
expiration et rappels.

Statuts d'une pièce (le document le plus récent de ce type) :
  missing  : jamais envoyée
  pending  : envoyée, en attente de vérification par le back-office
  rejected : refusée (motif dans rejection_reason), à renvoyer
  verified : vérifiée
  expiring : vérifiée mais expire dans moins de DOCUMENT_EXPIRY_REMINDER_DAYS jours
  expired  : vérifiée mais expirée

Une pièce à expiration (EXPIRING_DOCUMENTS) bloque le travail quand tous ses
documents vérifiés ont expiré : le travailleur ne voit plus les demandes et ne
peut plus se mettre en ligne tant que le nouveau n'est pas vérifié.
"""
import logging
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from .models import EXPIRING_DOCUMENTS, REQUIRED_DOCUMENTS, DocumentType, WorkerDocument

logger = logging.getLogger(__name__)
REMINDER_LOCK = "ozk:document-expiry-reminders"


def reminder_days() -> int:
    return settings.DOCUMENT_EXPIRY_REMINDER_DAYS


def is_valid(doc, today) -> bool:
    return doc.is_verified and (doc.expires_at is None or doc.expires_at >= today)


def _status(latest, today) -> str:
    if latest is None:
        return "missing"
    if not latest.is_verified:
        return "rejected" if latest.rejection_reason else "pending"
    if latest.expires_at and latest.expires_at < today:
        return "expired"
    if latest.expires_at and latest.expires_at <= today + timedelta(days=reminder_days()):
        return "expiring"
    return "verified"


def document_states(worker, today=None) -> list[dict]:
    """Une entrée par pièce exigée. Utilise worker.documents.all() (préchargeable)."""
    today = today or timezone.localdate()
    grouped = {doc_type: [] for doc_type in REQUIRED_DOCUMENTS}
    for doc in worker.documents.all():  # plus récent d'abord (Meta.ordering)
        if doc.doc_type in grouped:
            grouped[doc.doc_type].append(doc)
    states = []
    for doc_type, docs in grouped.items():
        verified = [d for d in docs if d.is_verified]
        valid = next((d for d in verified if is_valid(d, today)), None)
        states.append({
            "doc_type": doc_type,
            "label": DocumentType(doc_type).label,
            "needs_expiry": doc_type in EXPIRING_DOCUMENTS,
            "status": _status(docs[0] if docs else None, today),
            "latest": docs[0] if docs else None,
            "valid": valid,
            "blocking": doc_type in EXPIRING_DOCUMENTS and bool(verified) and valid is None,
        })
    return states


def missing_labels(worker) -> list[str]:
    """Pièces exigées sans document vérifié et valide."""
    return [s["label"] for s in document_states(worker) if s["valid"] is None]


def expired_documents(worker, today=None) -> list[tuple[str, object]]:
    """[(libellé, date d'expiration)] des pièces dont tous les documents vérifiés ont expiré."""
    today = today or timezone.localdate()
    latest = {}
    rows = worker.documents.filter(is_verified=True, doc_type__in=EXPIRING_DOCUMENTS)
    for doc_type, expires_at in rows.values_list("doc_type", "expires_at"):
        if doc_type in latest and latest[doc_type] is None:
            continue
        # Sans date connue (vérifié avant les dates d'expiration) : considéré valable
        latest[doc_type] = None if expires_at is None else max(expires_at, latest.get(doc_type) or expires_at)
    return [
        (DocumentType(doc_type).label, latest[doc_type])
        for doc_type in EXPIRING_DOCUMENTS
        if latest.get(doc_type) is not None and latest[doc_type] < today
    ]


def due_documents(queryset=None):
    """Documents vérifiés à renouveler (expirés ou bientôt), sauf ceux déjà remplacés."""
    from django.db.models import Exists, OuterRef
    queryset = WorkerDocument.objects.all() if queryset is None else queryset
    renewed = WorkerDocument.objects.filter(
        content_type=OuterRef("content_type"), object_id=OuterRef("object_id"), doc_type=OuterRef("doc_type"),
        is_verified=True, expires_at__gt=OuterRef("expires_at"),
    )
    limit = timezone.localdate() + timedelta(days=reminder_days())
    return (queryset.filter(is_verified=True, doc_type__in=EXPIRING_DOCUMENTS, expires_at__lte=limit)
            .exclude(Exists(renewed)))


def _send(worker, title: str, body: str, doc_type: str):
    from apps.notifications.models import NotificationType
    from apps.notifications.services import NotificationService
    try:
        NotificationService.send(
            worker.user, NotificationType.DOCUMENT_UPDATE, title, body,
            data={"screen": "Documents", "doc_type": doc_type},
        )
    except Exception:  # une notification ne doit jamais bloquer le back-office
        logger.exception("Notification document impossible pour %s", worker.user_id)


def notify_review(doc):
    """Prévient le travailleur qu'un document a été vérifié ou refusé."""
    worker = doc.content_object
    if worker is None:
        return
    label = doc.get_doc_type_display()
    if doc.is_verified:
        _send(worker, "Document vérifié", f"{label} : vérifié par OzkExpress.", doc.doc_type)
    elif doc.rejection_reason:
        _send(worker, "Document refusé",
              f"{label} refusé : {doc.rejection_reason} Envoyez-en un nouveau depuis « Mes documents ».",
              doc.doc_type)


def remind_document_expiry(force: bool = False) -> int:
    """
    Rappel DOCUMENT_EXPIRY_REMINDER_DAYS jours avant l'échéance, puis à l'expiration
    (le travailleur passe alors hors ligne s'il n'a pas de mission en cours).
    Au plus une fois par heure sauf force=True. Retourne le nombre de rappels envoyés.
    """
    if not force and not cache.add(REMINDER_LOCK, 1, 3600):
        return 0
    today = timezone.localdate()
    due = (WorkerDocument.objects
           .filter(is_verified=True, doc_type__in=EXPIRING_DOCUMENTS, expires_at__isnull=False,
                   expires_at__lte=today + timedelta(days=reminder_days()))
           .exclude(expiry_notice="expired")
           .select_related("content_type"))
    sent = 0
    for doc in due:
        stage = "expired" if doc.expires_at < today else "soon"
        if doc.expiry_notice == stage:
            continue
        renewed = WorkerDocument.objects.filter(
            content_type=doc.content_type, object_id=doc.object_id, doc_type=doc.doc_type,
            is_verified=True, expires_at__gt=doc.expires_at,
        ).exists()
        worker = doc.content_object
        if not renewed and worker is not None:
            _notify_expiry(worker, doc, stage)
            sent += 1
        doc.expiry_notice = "expired" if renewed else stage
        doc.save(update_fields=["expiry_notice"])
    return sent


def _notify_expiry(worker, doc, stage: str):
    label, day = doc.get_doc_type_display(), f"{doc.expires_at:%d/%m/%Y}"
    if stage == "soon":
        _send(worker, "Document bientôt expiré",
              f"{label} : expire le {day}. Envoyez le nouveau depuis « Mes documents » "
              "pour continuer à travailler sans interruption.", doc.doc_type)
        return
    _send(worker, "Document expiré",
          f"{label} : expiré le {day}. Vous ne recevez plus de demandes tant que le "
          "nouveau document n'est pas vérifié.", doc.doc_type)
    if worker.active_job() is None:
        worker.go_offline()
