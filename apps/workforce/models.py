from django.db import models
from django.contrib.gis.db import models as gis_models
from core.exceptions import BusinessLogicError
from core.models import BaseModel


class WorkerSuspended(BusinessLogicError):
    status_code = 403
    default_code = "worker_suspended"

    def __init__(self):
        super().__init__("Votre compte est suspendu. Contactez le support OzkExpress.")


class WorkerHasActiveJob(BusinessLogicError):
    """Une livraison ou une course est déjà en cours : une seule mission à la fois."""
    status_code = 409
    default_code = "active_job"

    def __init__(self, action: str):
        super().__init__(
            f"Vous avez déjà une livraison ou une course en cours : terminez-la avant de {action}.",
            code="active_job",
        )


# Statuts « en cours » des livraisons (accepted, pickup, in_progress) et des
# courses (accepted, driver_arriving, in_progress)
ACTIVE_JOB_STATUSES = ("accepted", "pickup", "driver_arriving", "in_progress")


class WorkerPendingValidation(BusinessLogicError):
    status_code = 403
    default_code = "worker_pending"

    def __init__(self):
        super().__init__(
            "Votre compte est en cours de validation par OzkExpress. "
            "Vous pourrez travailler dès qu'il sera validé."
        )


class WorkerDocumentExpired(BusinessLogicError):
    """Un document vérifié (assurance, vignette...) a expiré sans remplaçant vérifié."""
    status_code = 403
    default_code = "document_expired"

    def __init__(self, expired):
        names = ", ".join(f"{label.lower()} ({day:%d/%m/%Y})" for label, day in expired)
        super().__init__(
            f"Document expiré : {names}. Envoyez le nouveau depuis « Mes documents » : "
            "vous pourrez reprendre dès qu'il sera vérifié par OzkExpress.",
            code="document_expired",
        )


class WorkerDebtTooHigh(BusinessLogicError):
    status_code = 403
    default_code = "commission_debt"

    def __init__(self, debt, limit):
        super().__init__(
            f"Commissions dues : {int(debt)} F (plafond {int(limit)} F). "
            "Réglez-les à OzkExpress pour vous remettre en ligne."
        )


class WorkerStatus(models.TextChoices):
    PENDING = "pending", "En attente de validation"
    ACTIVE = "active", "Actif"
    SUSPENDED = "suspended", "Suspendu"
    ONLINE = "online", "En ligne"
    OFFLINE = "offline", "Hors ligne"
    BUSY = "busy", "En course"


# Statuts posés par le back-office : un changement de présence (en ligne,
# hors ligne, déconnexion WebSocket…) ne doit jamais les écraser.
BACKOFFICE_STATUSES = {WorkerStatus.PENDING, WorkerStatus.SUSPENDED}


class VehicleType(models.TextChoices):
    MOTO = "moto", "Moto-taxi"
    TRICYCLE = "tricycle", "Tricycle (Katakatani)"
    CAR = "car", "Voiture"
    VAN = "van", "Van / Fourgonnette"


class MomoProvider(models.TextChoices):
    ORANGE_MONEY = "orange_money", "Orange Money"
    WAVE = "wave", "Wave"


class DocumentType(models.TextChoices):
    NATIONAL_ID = "national_id", "Carte d'identité nationale"
    DRIVER_LICENSE = "driver_license", "Permis de conduire"
    VEHICLE_REGISTRATION = "vehicle_registration", "Carte grise"
    INSURANCE = "insurance", "Assurance véhicule"
    VIGNETTE = "vignette", "Vignette"
    TECHNICAL_VISIT = "technical_visit", "Visite technique"
    PHOTO = "photo", "Photo d'identité"


# Pièces exigées de tout coursier ou chauffeur, quel que soit le véhicule (ordre d'affichage)
REQUIRED_DOCUMENTS = (
    DocumentType.NATIONAL_ID, DocumentType.PHOTO, DocumentType.DRIVER_LICENSE,
    DocumentType.VEHICLE_REGISTRATION, DocumentType.INSURANCE, DocumentType.VIGNETTE,
    DocumentType.TECHNICAL_VISIT,
)
# Pièces à date d'expiration : rappel avant l'échéance, puis plus de travail
# tant qu'un nouveau document n'est pas vérifié
EXPIRING_DOCUMENTS = (
    DocumentType.DRIVER_LICENSE, DocumentType.INSURANCE, DocumentType.VIGNETTE,
    DocumentType.TECHNICAL_VISIT,
)


def document_upload_path(instance, filename):
    """Nom aléatoire : l'adresse du fichier (pièce d'identité...) ne se devine pas."""
    import uuid
    from pathlib import PurePath
    return f"worker_documents/{uuid.uuid4().hex}{PurePath(filename).suffix.lower()}"


class BaseWorker(BaseModel):
    """
    Modèle abstrait commun aux coursiers et chauffeurs.
    Contient: profil, véhicule complet, GPS, notation, documents.
    """
    user = models.OneToOneField(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="%(class)s_profile",
    )
    status = models.CharField(
        max_length=20,
        choices=WorkerStatus.choices,
        default=WorkerStatus.PENDING,
        db_index=True,
    )

    # ── Véhicule ──────────────────────────────────────────────
    vehicle_type = models.CharField(
        max_length=20,
        choices=VehicleType.choices,
        default=VehicleType.MOTO,
        db_index=True,
    )
    vehicle_brand = models.CharField(max_length=100, help_text="Marque (ex: Yamaha, Honda, Bajaj)")
    vehicle_model = models.CharField(max_length=100, help_text="Modèle (ex: YBR 125, CB 150)")
    vehicle_year = models.PositiveSmallIntegerField(null=True, blank=True)
    vehicle_color = models.CharField(max_length=50, blank=True)
    vehicle_plate = models.CharField(
        max_length=20, unique=True,
        help_text="Numéro de plaque d'immatriculation"
    )
    chassis_number = models.CharField(
        max_length=50, unique=True,
        help_text="Numéro de châssis (numéro sachis)"
    )

    # ── Documents réglementaires ───────────────────────────────
    insurance_expiry = models.DateField(
        null=True, blank=True,
        help_text="Date d'expiration de l'assurance"
    )
    vignette_expiry = models.DateField(
        null=True, blank=True,
        help_text="Date d'expiration de la vignette"
    )
    technical_visit_expiry = models.DateField(
        null=True, blank=True,
        help_text="Date d'expiration de la visite technique"
    )

    # ── Permis de conduire ────────────────────────────────────
    license_number = models.CharField(max_length=50, unique=True)

    # ── Mobile Money : le client paie directement le travailleur ──
    momo_provider = models.CharField(max_length=20, choices=MomoProvider.choices, blank=True)
    momo_phone = models.CharField(max_length=20, blank=True, help_text="Numéro Orange Money ou Wave (+223…)")
    momo_verified_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Vérifié par le back-office : le titulaire du numéro est bien le travailleur",
    )

    # GPS temps réel
    last_known_location = gis_models.PointField(null=True, blank=True, srid=4326)
    last_location_update = models.DateTimeField(null=True, blank=True)

    # Statistiques
    rating = models.DecimalField(max_digits=3, decimal_places=2, default=5.00)
    total_trips = models.PositiveIntegerField(default=0)
    total_earnings = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    # Disponibilité
    is_available = models.BooleanField(default=False, db_index=True)

    class Meta:
        abstract = True
        indexes = [
            models.Index(fields=["status", "is_available"]),
        ]

    # Le champ `status` sert à la fois à la validation (pending/suspended) et à la
    # présence (online/offline/busy). Une décision du back-office (compte en
    # attente ou suspendu) ne doit jamais être écrasée par un changement de présence :
    # seul `approve()` fait sortir un travailleur de l'attente.

    @property
    def is_suspended(self):
        return self.status == WorkerStatus.SUSPENDED

    @property
    def is_pending(self):
        return self.status == WorkerStatus.PENDING

    @property
    def commission_debt(self):
        """Commissions dues à OZK (paiements reçus en direct) : solde négatif du portefeuille."""
        from decimal import Decimal
        from apps.payments.models import Wallet
        balance = Wallet.objects.filter(user_id=self.user_id).values_list("balance", flat=True).first()
        return max(Decimal("0"), -(balance or Decimal("0")))

    def ensure_can_work(self):
        from django.conf import settings
        if self.is_suspended:
            raise WorkerSuspended()
        if self.is_pending:
            raise WorkerPendingValidation()
        from .documents import expired_documents
        expired = expired_documents(self)
        if expired:
            raise WorkerDocumentExpired(expired)
        limit = settings.COMMISSION_DEBT_LIMIT
        if self.commission_debt > limit:
            raise WorkerDebtTooHigh(self.commission_debt, limit)

    def active_job(self):
        """Livraison ou course en cours de ce travailleur, sinon None."""
        for related in ("service_requests", "ride_requests"):  # coursier : les deux ; chauffeur : courses
            manager = getattr(self, related, None)
            job = manager.filter(status__in=ACTIVE_JOB_STATUSES).first() if manager is not None else None
            if job is not None:
                return job
        return None

    def ensure_free(self, action: str = "accepter une autre demande"):
        if self.active_job() is not None:
            raise WorkerHasActiveJob(action)

    def _set_presence(self, status, available):
        if self.status in BACKOFFICE_STATUSES:
            status, available = self.status, False
        self.status = status
        self.is_available = available
        self.save(update_fields=["status", "is_available", "updated_at"])

    def go_online(self):
        self.ensure_can_work()
        self._set_presence(WorkerStatus.ONLINE, True)

    def go_offline(self):
        self._set_presence(WorkerStatus.OFFLINE, False)

    def set_busy(self):
        self._set_presence(WorkerStatus.BUSY, False)

    def set_available(self):
        self._set_presence(WorkerStatus.ONLINE, True)

    # ── Décisions du back-office ──
    def approve(self):
        """Valide le compte : le travailleur peut se mettre en ligne."""
        self.status = WorkerStatus.OFFLINE
        self.is_available = False
        self.save(update_fields=["status", "is_available", "updated_at"])

    def suspend(self):
        self.status = WorkerStatus.SUSPENDED
        self.is_available = False
        self.save(update_fields=["status", "is_available", "updated_at"])

    # ── Mobile Money ──
    @property
    def has_verified_momo(self):
        return bool(self.momo_provider and self.momo_phone and self.momo_verified_at)

    def verify_momo(self):
        """Back-office : le nom du titulaire du numéro correspond au travailleur."""
        from django.utils import timezone
        if not (self.momo_provider and self.momo_phone):
            raise BusinessLogicError("Aucun numéro Mobile Money renseigné.")
        self.momo_verified_at = timezone.now()
        self.save(update_fields=["momo_verified_at", "updated_at"])

    def update_location(self, latitude: float, longitude: float):
        from django.utils import timezone
        from django.contrib.gis.geos import Point
        self.last_known_location = Point(longitude, latitude, srid=4326)
        self.last_location_update = timezone.now()
        self.save(update_fields=["last_known_location", "last_location_update", "updated_at"])

    def __str__(self):
        return f"{self.__class__.__name__} - {self.user.get_full_name()}"


class WorkerDocument(BaseModel):
    """
    Document uploadé par un travailleur (permis, CNI, carte grise...).
    Partagé entre Courier et Driver via content_type / object_id (GenericFK).
    """
    from django.contrib.contenttypes.fields import GenericForeignKey
    from django.contrib.contenttypes.models import ContentType

    content_type = models.ForeignKey(
        "contenttypes.ContentType", on_delete=models.CASCADE
    )
    object_id = models.UUIDField()
    # Coursier ou chauffeur propriétaire (côté inverse : GenericRelation `documents`)
    content_object = GenericForeignKey("content_type", "object_id")

    doc_type = models.CharField(max_length=30, choices=DocumentType.choices)
    file = models.FileField(upload_to=document_upload_path)
    expires_at = models.DateField(
        "date d'expiration", null=True, blank=True,
        help_text="Obligatoire pour le permis, l'assurance, la vignette et la visite technique.",
    )
    is_verified = models.BooleanField(default=False)
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        "accounts.User",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="verified_documents",
    )
    rejection_reason = models.TextField(blank=True)
    # Dernier rappel d'expiration envoyé : "" (aucun), "soon" (avant l'échéance), "expired"
    expiry_notice = models.CharField(max_length=10, blank=True, default="", editable=False)

    class Meta:
        verbose_name = "Document travailleur"
        verbose_name_plural = "Documents travailleurs"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["content_type", "object_id", "doc_type"])]

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.is_verified and self.doc_type in EXPIRING_DOCUMENTS and not self.expires_at:
            raise ValidationError(
                {"expires_at": "Indiquez la date d'expiration lue sur le document avant de le vérifier."}
            )

    def verify(self, admin_user):
        from django.utils import timezone
        self.is_verified = True
        self.verified_at = timezone.now()
        self.verified_by = admin_user
        self.rejection_reason = ""
        self.save(update_fields=["is_verified", "verified_at", "verified_by", "rejection_reason"])

    def reject(self, reason: str, admin_user=None):
        from django.utils import timezone
        self.is_verified = False
        self.rejection_reason = reason
        self.verified_at = timezone.now()
        self.verified_by = admin_user
        self.save(update_fields=["is_verified", "rejection_reason", "verified_at", "verified_by"])

    def __str__(self):
        return f"{self.get_doc_type_display()} - {self.object_id}"
