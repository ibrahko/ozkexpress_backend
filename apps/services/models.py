from django.db import models
from django.contrib.gis.db import models as gis_models
from core.exceptions import BusinessLogicError
from core.models import BaseModel
from .dispatch import AnnouncesToWorkers


class RequestStatus(models.TextChoices):
    PENDING = "pending", "En attente de coursier"
    ACCEPTED = "accepted", "Acceptée"
    PICKUP = "pickup", "En route vers le départ"
    IN_PROGRESS = "in_progress", "En cours"
    DELIVERED = "delivered", "Livrée"
    CANCELLED = "cancelled", "Annulée"
    FAILED = "failed", "Échouée"


class CancellationReason(models.TextChoices):
    CLIENT_REQUEST = "client_request", "Annulation client"
    EXPIRED = "expired", "Aucun coursier n'a accepté à temps"
    COURIER_UNAVAILABLE = "courier_unavailable", "Coursier indisponible"
    ADDRESS_ISSUE = "address_issue", "Problème d'adresse"
    PAYMENT_FAILED = "payment_failed", "Paiement échoué"
    OTHER = "other", "Autre"


class AssignmentType(models.TextChoices):
    """Mode d'attribution de la demande (aligné sur l'app mobile)."""
    BROADCAST = "broadcast", "Diffusion aux coursiers proches"
    DIRECT = "direct", "Coursier choisi par le client"


class PaymentMethod(models.TextChoices):
    """Moyens de paiement proposés par l'app mobile (écran C3)."""
    CASH = "cash", "Espèces"
    MOMO_COURIER = "momo_courier", "Mobile Money au coursier"
    ORANGE_MONEY = "orange_money", "Orange Money"
    MTN_MOMO = "mtn_momo", "MTN MoMo"
    WAVE = "wave", "Wave"
    STRIPE = "stripe", "Carte bancaire"


# Le client paie le coursier directement : OZK n'encaisse rien, le coursier
# doit la commission (même comptabilité que les espèces).
PAID_TO_COURIER = {PaymentMethod.CASH, PaymentMethod.MOMO_COURIER}


class PaymentNotConfirmed(BusinessLogicError):
    """Livraison payée au coursier : il doit confirmer la réception avant « Livré »."""
    status_code = 409
    default_code = "payment_not_confirmed"

    def __init__(self):
        super().__init__("Confirmez d'abord la réception du paiement (« Paiement reçu »).")


class MomoNumberRequired(BusinessLogicError):
    status_code = 403
    default_code = "momo_required"

    def __init__(self):
        super().__init__(
            "Cette commande se paie par Mobile Money au coursier : ajoutez votre numéro "
            "Orange Money ou Wave dans votre profil et faites-le vérifier."
        )


class InvalidTransition(BusinessLogicError):
    """Changement de statut interdit (ou déjà effectué par quelqu'un d'autre)."""
    status_code = 409
    default_code = "invalid_transition"


# Machines à états : statut courant → statuts atteignables
DELIVERY_TRANSITIONS = {
    RequestStatus.PENDING: {RequestStatus.ACCEPTED, RequestStatus.CANCELLED},
    RequestStatus.ACCEPTED: {RequestStatus.PICKUP, RequestStatus.CANCELLED},
    RequestStatus.PICKUP: {RequestStatus.IN_PROGRESS, RequestStatus.CANCELLED},
    RequestStatus.IN_PROGRESS: {RequestStatus.DELIVERED, RequestStatus.FAILED},
}


class RideNotForWorker(BusinessLogicError):
    """Course à moto proposée à un chauffeur, ou chauffeur privé proposé à un coursier."""
    status_code = 403
    default_code = "ride_not_for_worker"

    def __init__(self, for_courier: bool):
        super().__init__(
            "Cette course est réservée aux coursiers." if for_courier
            else "Cette course est réservée aux chauffeurs (le client a son véhicule).",
            code="ride_not_for_worker",
        )


def _transition(instance, transitions, new_status, **fields):
    """
    Passe `instance` à `new_status` si la machine à états l'autorise.
    L'UPDATE est conditionné au statut lu (compare-and-set) : si une autre
    requête a modifié la commande entre-temps (deux coursiers qui acceptent
    en même temps, double appui sur « Livré »…), aucune ligne n'est mise à
    jour et InvalidTransition est levée — pas de verrou ni de double gain.
    """
    from django.utils import timezone

    current = instance.status
    if new_status not in transitions.get(current, set()):
        raise InvalidTransition(
            f"Transition impossible : {current} → {new_status}."
        )
    fields["updated_at"] = timezone.now()
    updated = type(instance).objects.filter(pk=instance.pk, status=current).update(
        status=new_status, **fields
    )
    if not updated:
        raise InvalidTransition("Cette commande a été modifiée entre-temps.")
    instance.status = new_status
    for name, value in fields.items():
        setattr(instance, name, value)
    if current == "pending":  # acceptée ou annulée : elle sort des listes des travailleurs
        from .dispatch import announce
        announce(instance.dispatch_kind)


class ServiceRequest(AnnouncesToWorkers, BaseModel):
    """
    Demande de livraison de colis par un client à un coursier.
    """
    DISPATCH_KIND = "courier"
    client = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="service_requests",
        limit_choices_to={"user_type": "client"},
    )
    courier = models.ForeignKey(
        "couriers.Courier",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="service_requests",
    )

    # Départ
    pickup_address = models.TextField()
    pickup_location = gis_models.PointField(srid=4326)
    pickup_contact_name = models.CharField(max_length=100, blank=True)
    pickup_contact_phone = models.CharField(max_length=20, blank=True)
    pickup_instructions = models.TextField(blank=True)

    # Arrivée
    delivery_address = models.TextField()
    delivery_location = gis_models.PointField(srid=4326)
    delivery_contact_name = models.CharField(max_length=100, blank=True)
    delivery_contact_phone = models.CharField(max_length=20, blank=True)
    delivery_instructions = models.TextField(blank=True)

    # Colis
    package_description = models.TextField(blank=True)
    package_size = models.CharField(max_length=10, default="small")
    is_fragile = models.BooleanField(default=False)
    estimated_weight_kg = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True
    )
    # Photos facultatives : le colis vu par le client, puis au retrait par le coursier
    package_photo = models.ImageField(upload_to="deliveries/package/", null=True, blank=True)
    pickup_photo = models.ImageField(upload_to="deliveries/pickup/", null=True, blank=True)

    # Code de remise : le destinataire le donne au coursier, qui le saisit pour
    # terminer la livraison. Vide pour les livraisons créées avant (pas exigé).
    delivery_code = models.CharField(max_length=4, blank=True, default="")

    # Tarification
    estimated_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    final_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    distance_km = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    tip_amount = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text="Pourboire du client (100 % reversé au coursier)",
    )

    # Quartiers rattachés (statistiques : trajets les plus demandés)
    pickup_zone = models.ForeignKey(
        "services.Zone", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="pickups_services",
    )
    delivery_zone = models.ForeignKey(
        "services.Zone", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="deliveries_services",
    )

    # Attribution & paiement (envoyés par l'app mobile)
    assignment_type = models.CharField(
        max_length=10, choices=AssignmentType.choices, default=AssignmentType.BROADCAST
    )
    broadcast_radius_km = models.PositiveSmallIntegerField(default=5)
    preferred_courier = models.ForeignKey(
        "couriers.Courier",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="preferred_requests",
        help_text="Renseigné uniquement en attribution directe",
    )
    payment_method = models.CharField(
        max_length=20, choices=PaymentMethod.choices, default=PaymentMethod.CASH
    )
    payment_received_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Le coursier a confirmé avoir reçu le paiement (espèces ou Mobile Money)",
    )

    # Statut
    status = models.CharField(
        max_length=20, choices=RequestStatus.choices, default=RequestStatus.PENDING, db_index=True
    )
    cancellation_reason = models.CharField(
        max_length=30, choices=CancellationReason.choices, blank=True
    )
    cancellation_note = models.TextField(blank=True)

    # Timing
    accepted_at = models.DateTimeField(null=True, blank=True)
    picked_up_at = models.DateTimeField(null=True, blank=True)
    delivered_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    # Évaluation
    client_rating = models.PositiveSmallIntegerField(null=True, blank=True)
    client_review = models.TextField(blank=True)

    class Meta:
        verbose_name = "Demande de livraison"
        verbose_name_plural = "Demandes de livraison"
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["client", "status"]),
            models.Index(fields=["courier", "status"]),
        ]

    def __str__(self):
        return f"Livraison #{str(self.id)[:8]} - {self.get_status_display()}"

    def save(self, *args, **kwargs):
        if self._state.adding and not self.delivery_code:
            from .handover import new_delivery_code
            self.delivery_code = new_delivery_code()
        super().save(*args, **kwargs)

    def accept(self, courier):
        """Atomique : si deux coursiers acceptent en même temps, un seul gagne."""
        from django.utils import timezone
        courier.ensure_can_work()  # compte en attente ou suspendu : refusé
        courier.ensure_free()  # une seule mission à la fois
        if self.payment_method == PaymentMethod.MOMO_COURIER and not courier.has_verified_momo:
            raise MomoNumberRequired()
        _transition(
            self, DELIVERY_TRANSITIONS, RequestStatus.ACCEPTED,
            courier=courier, accepted_at=timezone.now(),
        )
        courier.set_busy()

    def mark_pickup(self):
        _transition(self, DELIVERY_TRANSITIONS, RequestStatus.PICKUP)

    def mark_in_progress(self):
        from django.utils import timezone
        _transition(
            self, DELIVERY_TRANSITIONS, RequestStatus.IN_PROGRESS,
            picked_up_at=timezone.now(),
        )

    def mark_delivered(self):
        from django.db import transaction
        from django.utils import timezone
        # P4 : figer le prix final (à défaut, le prix estimé)
        final_price = self.final_price if self.final_price is not None else self.estimated_price
        with transaction.atomic():
            _transition(
                self, DELIVERY_TRANSITIONS, RequestStatus.DELIVERED,
                delivered_at=timezone.now(), final_price=final_price,
            )
            if self.courier:
                self.courier.set_available()
                self.courier.total_trips = models.F("total_trips") + 1
                self.courier.save(update_fields=["total_trips"])
                self._create_courier_earning()

    def _create_courier_earning(self):
        """
        P4 : gain du coursier = prix − commission entreprise.
        Commission = frais de service (400 F) de jour ; la nuit, la majoration
        est en plus répartie 85 % coursier / 15 % entreprise (split_night_surcharge).
        Le portefeuille du coursier est mis à jour dans la foulée (voir Wallet.apply_earning).
        """
        from decimal import Decimal
        from apps.couriers.models import CourierEarning
        from apps.payments.models import Wallet
        from .pricing import split_night_surcharge

        if self.final_price is None or self.courier is None:
            return
        if CourierEarning.objects.filter(service_request=self).exists():
            return  # idempotent

        gross = Decimal(self.final_price)
        commission, _net = split_night_surcharge(gross, self.distance_km, kind="delivery")
        commission = min(commission, gross)
        rate = (commission / gross * Decimal("100")).quantize(Decimal("0.01")) if gross else Decimal("0.00")
        CourierEarning.objects.create(
            courier=self.courier,
            service_request=self,
            gross_amount=gross,
            commission_rate=rate,
            commission_amount=commission,
            net_amount=gross - commission,
        )
        Wallet.apply_earning(
            self.courier.user,
            net=gross - commission,
            commission=commission,
            paid_in_cash=not self.is_paid_electronically(),
        )

    def is_paid_electronically(self) -> bool:
        """
        Vrai seulement si OZK a réellement encaissé : transaction confirmée par le
        provider (webhook signé). Choisir « Wave » ne suffit pas : sans paiement
        confirmé, le client a réglé le coursier en main propre, et la livraison
        est comptée comme payée en espèces (le coursier doit la commission).
        """
        if self.is_paid_to_courier:
            return False
        from apps.payments.models import PaymentStatus, Transaction
        return Transaction.objects.filter(service_request=self, status=PaymentStatus.COMPLETED).exists()

    @property
    def is_paid_to_courier(self) -> bool:
        return self.payment_method in PAID_TO_COURIER

    def mark_payment_received(self):
        """
        Le coursier confirme avoir reçu le paiement, en vérifiant le SMS de son
        opérateur pour le Mobile Money (jamais l'écran du client). Idempotent.
        """
        from django.utils import timezone
        if not self.is_paid_to_courier:
            raise BusinessLogicError("Cette commande est payée à OzkExpress, pas au coursier.")
        if self.status not in (RequestStatus.ACCEPTED, RequestStatus.PICKUP, RequestStatus.IN_PROGRESS):
            raise InvalidTransition("Le paiement se confirme pendant la livraison.")
        type(self).objects.filter(pk=self.pk, payment_received_at__isnull=True).update(
            payment_received_at=timezone.now()
        )
        self.refresh_from_db(fields=["payment_received_at"])

    def ensure_payment_collected(self):
        if self.is_paid_to_courier and self.payment_received_at is None:
            raise PaymentNotConfirmed()

    def cancel(self, reason: str = CancellationReason.OTHER, note: str = ""):
        from django.utils import timezone
        _transition(
            self, DELIVERY_TRANSITIONS, RequestStatus.CANCELLED,
            cancellation_reason=reason, cancellation_note=note, cancelled_at=timezone.now(),
        )
        if self.courier:
            self.courier.set_available()


class RideStatus(models.TextChoices):
    PENDING = "pending", "En attente de chauffeur"
    ACCEPTED = "accepted", "Acceptée"
    DRIVER_ARRIVING = "driver_arriving", "Chauffeur en route"
    IN_PROGRESS = "in_progress", "Course en cours"
    COMPLETED = "completed", "Terminée"
    CANCELLED = "cancelled", "Annulée"


RIDE_TRANSITIONS = {
    RideStatus.PENDING: {RideStatus.ACCEPTED, RideStatus.CANCELLED},
    RideStatus.ACCEPTED: {RideStatus.DRIVER_ARRIVING, RideStatus.IN_PROGRESS, RideStatus.CANCELLED},
    RideStatus.DRIVER_ARRIVING: {RideStatus.IN_PROGRESS, RideStatus.CANCELLED},
    RideStatus.IN_PROGRESS: {RideStatus.COMPLETED},
}


class RideRequest(AnnouncesToWorkers, BaseModel):
    """
    Demande de course / transport de personnes.
      - course à moto (cas courant) : prise par un coursier ;
      - « chauffeur privé » (client_has_own_vehicle) ou location de la flotte
        avec chauffeur : prise par un chauffeur.
    """
    DISPATCH_KIND = "driver"
    client = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="ride_requests",
        limit_choices_to={"user_type": "client"},
    )
    driver = models.ForeignKey(
        "drivers.Driver",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ride_requests",
    )
    # Course à moto : le coursier qui transporte le client
    courier = models.ForeignKey(
        "couriers.Courier",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ride_requests",
    )
    # Si location de véhicule de la flotte
    fleet_rental = models.ForeignKey(
        "fleet.VehicleRental",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ride_requests",
    )

    # Départ et destination
    pickup_address = models.TextField()
    pickup_location = gis_models.PointField(srid=4326)
    dropoff_address = models.TextField()
    dropoff_location = gis_models.PointField(srid=4326)

    # Infos course
    passenger_count = models.PositiveSmallIntegerField(default=1)
    client_has_own_vehicle = models.BooleanField(
        default=False,
        help_text="True si le client a son propre véhicule et cherche un chauffeur"
    )
    special_instructions = models.TextField(blank=True)

    # Diffusion, comme pour les colis : rayon de départ (élargi avec le temps,
    # voir nearby_pending) ou attribution directe au coursier / chauffeur choisi,
    # seul à voir la course.
    broadcast_radius_km = models.PositiveSmallIntegerField(default=5)
    preferred_courier = models.ForeignKey(
        "couriers.Courier", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="preferred_rides",
    )
    preferred_driver = models.ForeignKey(
        "drivers.Driver", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="preferred_rides",
    )

    # Tarification
    estimated_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    final_price = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    distance_km = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    duration_minutes = models.PositiveSmallIntegerField(null=True, blank=True)
    tip_amount = models.DecimalField(
        max_digits=10, decimal_places=2, default=0,
        help_text="Pourboire du client (100 % reversé au chauffeur)",
    )

    # Quartiers rattachés (statistiques)
    pickup_zone = models.ForeignKey(
        "services.Zone", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="pickups_rides",
    )
    dropoff_zone = models.ForeignKey(
        "services.Zone", on_delete=models.SET_NULL, null=True, blank=True,
        related_name="dropoffs_rides",
    )

    # Statut
    status = models.CharField(
        max_length=20, choices=RideStatus.choices, default=RideStatus.PENDING, db_index=True
    )

    # Timing
    accepted_at = models.DateTimeField(null=True, blank=True)
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    # Évaluation
    client_rating = models.PositiveSmallIntegerField(null=True, blank=True)
    client_review = models.TextField(blank=True)

    class Meta:
        verbose_name = "Demande de course"
        verbose_name_plural = "Demandes de course"
        indexes = [
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["client", "status"]),
            models.Index(fields=["driver", "status"]),
            models.Index(fields=["courier", "status"]),
        ]

    def __str__(self):
        return f"Course #{str(self.id)[:8]} - {self.get_status_display()}"

    @property
    def for_courier(self) -> bool:
        """Course à moto (coursier) ; sinon chauffeur privé ou location avec chauffeur."""
        return not self.client_has_own_vehicle and self.fleet_rental_id is None

    @property
    def dispatch_kind(self) -> str:
        return "courier" if self.for_courier else "driver"

    @property
    def worker(self):
        """Coursier ou chauffeur assigné (None tant que la course est en attente)."""
        return self.courier or self.driver

    def accept(self, worker):
        """
        `worker` : Courier (course à moto) ou Driver (chauffeur privé).
        Atomique : si deux travailleurs acceptent en même temps, un seul gagne.
        """
        from django.utils import timezone
        from apps.couriers.models import Courier
        is_courier = isinstance(worker, Courier)
        if is_courier != self.for_courier:
            raise RideNotForWorker(self.for_courier)
        worker.ensure_can_work()  # compte en attente ou suspendu : refusé
        worker.ensure_free()  # une seule mission à la fois
        _transition(
            self, RIDE_TRANSITIONS, RideStatus.ACCEPTED,
            accepted_at=timezone.now(), **{"courier" if is_courier else "driver": worker},
        )
        worker.set_busy()

    def start(self):
        from django.utils import timezone
        _transition(self, RIDE_TRANSITIONS, RideStatus.IN_PROGRESS, started_at=timezone.now())

    def complete(self):
        from django.db import transaction
        from django.utils import timezone
        # Figer le prix final (à défaut, le prix estimé) — aligné sur les livraisons
        final_price = self.final_price if self.final_price is not None else self.estimated_price
        with transaction.atomic():
            _transition(
                self, RIDE_TRANSITIONS, RideStatus.COMPLETED,
                completed_at=timezone.now(), final_price=final_price,
            )
            worker = self.worker
            if worker:
                worker.set_available()
                worker.total_trips = models.F("total_trips") + 1
                worker.save(update_fields=["total_trips"])
                self._create_worker_earning()

    def cancel(self):
        _transition(self, RIDE_TRANSITIONS, RideStatus.CANCELLED)
        if self.worker:
            self.worker.set_available()

    def earning_model(self):
        """Gain d'une course : CourierEarning (moto) ou DriverEarning (chauffeur)."""
        from apps.couriers.models import CourierEarning
        from apps.drivers.models import DriverEarning
        return CourierEarning if self.courier_id else DriverEarning

    def _create_worker_earning(self):
        """
        Gain du coursier ou du chauffeur = prix − commission entreprise.
        Commission = frais de service (400 F) de jour ; la nuit, la majoration
        est en plus répartie 85 % travailleur / 15 % entreprise (split_night_surcharge).
        """
        from decimal import Decimal
        from apps.payments.models import Wallet
        from .pricing import split_night_surcharge

        worker = self.worker
        if self.final_price is None or worker is None:
            return
        Earning = self.earning_model()
        if Earning.objects.filter(ride_request=self).exists():
            return  # idempotent

        gross = Decimal(self.final_price)
        commission, _net = split_night_surcharge(gross, self.distance_km, kind="ride")
        commission = min(commission, gross)
        rate = (commission / gross * Decimal("100")).quantize(Decimal("0.01")) if gross else Decimal("0.00")
        owner = {"courier": worker} if self.courier_id else {"driver": worker}
        Earning.objects.create(
            **owner,
            ride_request=self,
            gross_amount=gross,
            commission_rate=rate,
            commission_amount=commission,
            net_amount=gross - commission,
        )
        # Les courses n'ont pas encore de moyen de paiement : le client paie en espèces
        Wallet.apply_earning(worker.user, net=gross - commission, commission=commission, paid_in_cash=True)


class Zone(BaseModel):
    """
    Quartier de Bamako avec son point central.
    Permet au client de choisir « Djélibougou → Zone Industrielle » sans GPS :
    le centre du quartier sert de coordonnées pour le calcul du prix (200 F/km).
    """
    name = models.CharField(max_length=100, unique=True)
    commune = models.CharField(max_length=50, blank=True)
    center = gis_models.PointField(srid=4326)
    # is_active hérité de BaseModel : quartier désactivable sans suppression

    class Meta:
        verbose_name = "Quartier"
        verbose_name_plural = "Quartiers"
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.commune})" if self.commune else self.name


class ZoneDistance(BaseModel):
    """
    Distance routière réelle entre deux quartiers (saisie dans l'admin).
    Prioritaire sur le calcul haversine pour les paires fréquentes.
    La paire est symétrique : une seule entrée suffit (A→B vaut aussi B→A).
    """
    zone_from = models.ForeignKey(Zone, on_delete=models.CASCADE, related_name="distances_from")
    zone_to = models.ForeignKey(Zone, on_delete=models.CASCADE, related_name="distances_to")
    road_km = models.DecimalField(max_digits=6, decimal_places=2, help_text="Distance routière en km")

    class Meta:
        verbose_name = "Distance entre quartiers"
        verbose_name_plural = "Distances entre quartiers"
        constraints = [
            models.UniqueConstraint(fields=["zone_from", "zone_to"], name="unique_zone_pair"),
        ]

    def __str__(self):
        return f"{self.zone_from.name} → {self.zone_to.name} : {self.road_km} km"


class Message(BaseModel):
    """
    F3 : messagerie client ↔ coursier, liée à une demande de livraison.
    Accès limité au client et au coursier assigné (voir la vue `messages`).
    """
    service_request = models.ForeignKey(
        ServiceRequest, on_delete=models.CASCADE, related_name="messages"
    )
    sender = models.ForeignKey(
        "accounts.User", on_delete=models.CASCADE, related_name="sent_messages"
    )
    body = models.TextField(max_length=2000)
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "Message"
        verbose_name_plural = "Messages"
        ordering = ["created_at"]
        # Nom explicite : évite qu'un futur `makemigrations` ne détecte un
        # écart si l'algorithme de nommage auto de Django change de version.
        indexes = [
            models.Index(
                fields=["service_request", "created_at"], name="services_me_service_530197_idx"
            )
        ]

    def __str__(self):
        return f"Message de {self.sender_id} sur #{str(self.service_request_id)[:8]}"
