from rest_framework import filters, generics, mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.permissions import IsAuthenticated
from django_filters.rest_framework import DjangoFilterBackend
from django.db.models import Q
from core import review_access
from core.permissions import IsClient, IsCourier, IsCourierOrDriver
from core.throttles import ServiceCreateThrottle
from .handover import PhotoUploadSerializer, check_delivery_code, save_photo
from .models import (
    ServiceRequest, RideRequest, RequestStatus, RideStatus,
    CancellationReason, AssignmentType, Message, PaymentMethod, Zone,
)
from .serializers import (
    ServiceRequestSerializer, RideRequestSerializer, RatingSerializer, MessageSerializer,
    ZoneSerializer, QuoteRequestSerializer, TipSerializer,
)


class ZoneListView(generics.ListAPIView):
    """
    GET /api/v1/services/zones/ — quartiers de Bamako (sélecteur de l'app mobile).
    """
    serializer_class = ZoneSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None  # liste courte, chargée en une fois et cachée par l'app

    def get_queryset(self):
        return Zone.objects.filter(is_active=True).order_by("name")


class QuoteView(APIView):
    """
    POST /api/v1/services/quote/ — devis avant confirmation (source de vérité).
    Body : {"pickup": {lat, lng}, "delivery": {lat, lng}, "kind": "delivery"|"ride"}
    """
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from .pricing import quote

        serializer = QuoteRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        return Response(quote(data["pickup"], data["delivery"], data["kind"]))

# Escalade automatique de la diffusion (P5) :
# après 60 s sans acceptation → rayon élargi à 10 km min,
# après 180 s → visible par tous les coursiers en ligne.
ESCALATION_WIDEN_S = 60
ESCALATION_WIDEN_KM = 10
ESCALATION_OPEN_S = 180


def nearby_pending(qs, worker, direct_to_me=None):
    """
    Demandes en attente visibles par `worker` (coursier ou chauffeur) : point
    de départ dans le rayon de diffusion, élargi avec l'ancienneté de la
    demande (10 km après 1 min, sans limite après 3 min). `direct_to_me(r)` :
    demande adressée à ce travailleur, toujours visible. Position inconnue :
    toutes les demandes.
    """
    if not worker.last_known_location:
        return list(qs)
    from django.contrib.gis.db.models.functions import Distance
    from django.utils import timezone

    now = timezone.now()
    results = []
    for r in qs.annotate(pickup_distance=Distance("pickup_location", worker.last_known_location)):
        age_s = (now - r.created_at).total_seconds()
        if (direct_to_me and direct_to_me(r)) or age_s >= ESCALATION_OPEN_S:
            results.append(r)
            continue
        radius = float(getattr(r, "broadcast_radius_km", None) or 5)
        if age_s >= ESCALATION_WIDEN_S:
            radius = max(radius, ESCALATION_WIDEN_KM)
        if r.pickup_distance is None or r.pickup_distance.km <= radius:
            results.append(r)
    return results


def update_worker_rating(worker):
    """Note moyenne du coursier (livraisons + courses) ou du chauffeur (courses)."""
    from apps.couriers.models import Courier
    is_courier = isinstance(worker, Courier)
    rated = {"client_rating__isnull": False}
    ratings = list(
        RideRequest.objects.filter(**({"courier": worker} if is_courier else {"driver": worker}), **rated)
        .values_list("client_rating", flat=True)
    )
    if is_courier:
        ratings += list(ServiceRequest.objects.filter(courier=worker, **rated).values_list("client_rating", flat=True))
    if ratings:
        worker.rating = round(sum(ratings) / len(ratings), 2)
        worker.save(update_fields=["rating"])


# Course à moto (coursier) ; les autres (chauffeur privé, location) vont aux chauffeurs
MOTO_RIDES = Q(client_has_own_vehicle=False, fleet_rental__isnull=True)


def notify_new_message(req, msg):
    """Push à l'autre participant (client ou coursier) : ouvre directement le fil."""
    from apps.notifications.push import message, send_push_on_commit
    sender = msg.sender
    if sender.pk == req.client_id:
        recipient, title = (req.courier.user if req.courier else None), "Nouveau message du client"
    else:
        recipient, title = req.client, "Nouveau message de votre coursier"
    if recipient is None or not recipient.push_token:
        return
    preview = msg.body if len(msg.body) <= 120 else msg.body[:117] + "…"
    name = sender.first_name or ("Client" if sender.pk == req.client_id else "Coursier")
    data = {"screen": "Chat", "request_id": str(req.pk), "title": name}
    send_push_on_commit([message(recipient.push_token, title, preview, data)])


def open_to(worker):
    """Courses diffusées, ou adressées directement à `worker` (coursier ou chauffeur)."""
    from django.db.models import Q
    broadcast = Q(preferred_courier__isnull=True, preferred_driver__isnull=True)
    if worker is None:
        return broadcast
    field = "preferred_courier" if worker.__class__.__name__ == "Courier" else "preferred_driver"
    return broadcast | Q(**{field: worker})


def ride_worker(user):
    """Profil qui prend des courses : coursier (moto) ou chauffeur ; None sinon."""
    name = {"courier": "courier_profile", "driver": "driver_profile"}.get(user.user_type)
    return getattr(user, name, None) if name else None


class ExpiresStaleRequests:
    """
    Tâches de fond faites au passage : demandes en attente trop anciennes (au plus
    toutes les 30 s) et rappels d'expiration des documents (au plus toutes les heures).
    """

    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        from apps.workforce.documents import remind_document_expiry
        from .expiry import expire_stale_requests
        expire_stale_requests()
        remind_document_expiry()


class CreateListRetrieveViewSet(
    mixins.CreateModelMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin, viewsets.GenericViewSet,
):
    """
    Commandes : création et lecture seulement. Toute modification passe par les
    actions dédiées (accept, pickup, deliver, cancel…) qui respectent la machine
    à états. PUT/PATCH/DELETE ouverts permettaient à un coursier de modifier ou
    supprimer une commande en attente, et à un client d'effacer son historique.
    """


class ServiceRequestViewSet(ExpiresStaleRequests, CreateListRetrieveViewSet):
    """
    Demandes de livraison de colis.
    - Client : crée, consulte, annule, note
    - Coursier : consulte les demandes en attente, accepte, met à jour le statut
    """
    serializer_class = ServiceRequestSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ["status"]
    ordering_fields = ["created_at"]
    ordering = ["-created_at"]  # historique du plus récent au plus ancien

    def get_throttles(self):
        if self.action == "create":
            return [ServiceCreateThrottle()]
        if self.action == "photo":  # même limite que les documents (30 par heure)
            self.throttle_scope = "document_upload"
            return [*super().get_throttles(), ScopedRateThrottle()]
        return super().get_throttles()

    def get_queryset(self):
        from django.db.models import Q

        user = self.request.user
        if user.is_staff:
            return ServiceRequest.objects.select_related("client", "courier__user").all()
        if user.user_type == "courier":
            mine = ServiceRequest.objects.filter(courier__user=user)
            if self.action == "list":
                return mine  # « Mes livraisons » : uniquement les siennes
            # Détail ou acceptation d'une demande qu'il peut prendre (coordonnées
            # du client masquées par le serializer tant qu'il ne l'a pas acceptée)
            courier = getattr(user, "courier_profile", None)
            open_requests = ServiceRequest.objects.filter(status=RequestStatus.PENDING).filter(
                Q(assignment_type=AssignmentType.BROADCAST) | Q(preferred_courier=courier)
            )
            return mine | review_access.same_side(open_requests, user)
        return ServiceRequest.objects.select_related("courier__user").filter(client=user)

    def get_permissions(self):
        if self.action == "create":
            return [IsClient()]
        return [IsAuthenticated()]

    # ── Actions CLIENT ──────────────────────────────────────────────

    @action(detail=True, methods=["post"], permission_classes=[IsClient])
    def cancel(self, request, pk=None):
        """POST /api/v1/services/{id}/cancel/"""
        req = self.get_object()
        if req.client != request.user:
            return Response({"detail": "Non autorisé."}, status=status.HTTP_403_FORBIDDEN)
        if req.status not in (RequestStatus.PENDING, RequestStatus.ACCEPTED):
            return Response(
                {"detail": "Impossible d'annuler une livraison déjà en cours."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        req.cancel(reason=CancellationReason.CLIENT_REQUEST)
        return Response({"detail": "Livraison annulée."})

    @action(detail=True, methods=["post"], permission_classes=[IsClient])
    def rate(self, request, pk=None):
        """POST /api/v1/services/{id}/rate/"""
        req = self.get_object()
        if req.client != request.user:
            return Response({"detail": "Non autorisé."}, status=status.HTTP_403_FORBIDDEN)
        if req.status != RequestStatus.DELIVERED:
            return Response(
                {"detail": "Vous ne pouvez noter qu'une livraison terminée."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = RatingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        req.client_rating = serializer.validated_data["rating"]
        req.client_review = serializer.validated_data.get("review", "")
        req.save(update_fields=["client_rating", "client_review"])
        # Mettre à jour la note du coursier
        if req.courier:
            update_worker_rating(req.courier)
        return Response({"detail": "Merci pour votre évaluation."})

    @action(detail=True, methods=["post"], permission_classes=[IsClient])
    def tip(self, request, pk=None):
        """POST /api/v1/services/{id}/tip/ — pourboire (100 % pour le coursier)."""
        from django.db.models import F
        from apps.couriers.models import CourierEarning

        req = self.get_object()
        if req.client != request.user:
            return Response({"detail": "Non autorisé."}, status=status.HTTP_403_FORBIDDEN)
        if req.status != RequestStatus.DELIVERED:
            return Response(
                {"detail": "Le pourboire n'est possible qu'après la livraison."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = TipSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        amount = serializer.validated_data["amount"]

        delta = amount - req.tip_amount
        req.tip_amount = amount
        req.save(update_fields=["tip_amount", "updated_at"])
        # Répercuter sur le gain du coursier (sans commission sur le pourboire)
        CourierEarning.objects.filter(service_request=req).update(
            gross_amount=F("gross_amount") + delta,
            net_amount=F("net_amount") + delta,
        )
        return Response({"detail": "Pourboire enregistré. Merci !", "tip_amount": amount})

    # ── Actions COURSIER ────────────────────────────────────────────

    @action(detail=False, methods=["get"], permission_classes=[IsCourier])
    def available(self, request):
        """
        GET /api/v1/services/available/ — demandes en attente pour CE coursier.
        - broadcast : point de récupération dans le rayon de diffusion
          (si la position du coursier est connue, sinon toutes les diffusions)
        - direct : uniquement les demandes qui lui sont destinées
        """
        from django.db.models import Q

        courier = getattr(request.user, "courier_profile", None)
        if courier is None:
            return Response(
                {"detail": "Profil coursier introuvable. Contactez le support."},
                status=status.HTTP_403_FORBIDDEN,
            )
        courier.ensure_can_work()  # pas de demandes clients pour un compte non validé
        if courier.active_job() is not None:
            return Response([])  # une seule mission à la fois

        qs = (
            ServiceRequest.objects.filter(status=RequestStatus.PENDING)
            .select_related("client")
            .filter(Q(assignment_type=AssignmentType.BROADCAST) | Q(preferred_courier=courier))
        )
        if not courier.has_verified_momo:  # il ne pourrait pas les accepter
            qs = qs.exclude(payment_method=PaymentMethod.MOMO_COURIER)
        qs = review_access.same_side(qs, request.user)  # comptes d'examen à part

        # Rayon de diffusion élargi avec l'ancienneté ; attribution directe toujours visible
        results = nearby_pending(qs, courier, direct_to_me=lambda r: r.preferred_courier_id == courier.id)

        serializer = self.get_serializer(results, many=True)
        return Response(serializer.data)

    # ── F3 : Messagerie client ↔ coursier ──────────────────────────

    @action(detail=True, methods=["get", "post"], permission_classes=[IsAuthenticated])
    def messages(self, request, pk=None):
        """
        GET  /api/v1/services/{id}/messages/  — fil de discussion
        POST /api/v1/services/{id}/messages/  — envoyer { "body": "..." }
        Accès : client de la demande, coursier assigné, staff.
        """
        req = self.get_object()
        user = request.user
        is_client = req.client_id == user.id
        is_courier = req.courier is not None and req.courier.user_id == user.id
        if not (is_client or is_courier or user.is_staff):
            return Response({"detail": "Non autorisé."}, status=status.HTTP_403_FORBIDDEN)

        if request.method == "POST":
            body = str(request.data.get("body", "")).strip()
            if not body:
                return Response({"detail": "Message vide."}, status=status.HTTP_400_BAD_REQUEST)
            msg = Message.objects.create(service_request=req, sender=user, body=body[:2000])
            notify_new_message(req, msg)
            return Response(MessageSerializer(msg).data, status=status.HTTP_201_CREATED)

        from django.utils import timezone
        thread = req.messages.select_related("sender").order_by("created_at")
        # Les messages reçus sont marqués lus à l'ouverture du fil
        thread.filter(read_at__isnull=True).exclude(sender=user).update(read_at=timezone.now())
        return Response(MessageSerializer(thread, many=True).data)

    @action(detail=True, methods=["post"], permission_classes=[IsCourier])
    def accept(self, request, pk=None):
        """POST /api/v1/services/{id}/accept/"""
        req = self.get_object()
        if req.status != RequestStatus.PENDING:
            return Response(
                {"detail": "Cette demande n'est plus disponible."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        courier = getattr(request.user, "courier_profile", None)
        if courier is None:
            return Response(
                {"detail": "Profil coursier introuvable. Contactez le support."},
                status=status.HTTP_403_FORBIDDEN,
            )
        courier.ensure_can_work()
        # Attribution directe : réservée au coursier choisi
        if req.preferred_courier_id and req.preferred_courier_id != courier.id:
            return Response(
                {"detail": "Cette demande est réservée à un autre coursier."},
                status=status.HTTP_403_FORBIDDEN,
            )
        req.accept(courier)
        return Response(self.get_serializer(req).data)

    @action(detail=True, methods=["post"], permission_classes=[IsCourier])
    def pickup(self, request, pk=None):
        """POST /api/v1/services/{id}/pickup/ — coursier en route vers départ."""
        req = self._get_assigned(request)
        req.mark_pickup()
        return Response({"detail": "Statut mis à jour: en route vers le départ."})

    @action(detail=True, methods=["post"], permission_classes=[IsCourier])
    def start(self, request, pk=None):
        """POST /api/v1/services/{id}/start/ — colis récupéré, en livraison."""
        req = self._get_assigned(request)
        req.mark_in_progress()
        return Response({"detail": "Livraison en cours."})

    @action(detail=True, methods=["post"], permission_classes=[IsCourier])
    def payment_received(self, request, pk=None):
        """POST /api/v1/services/{id}/payment_received/ — espèces ou Mobile Money reçus par le coursier."""
        req = self._get_assigned(request)
        req.mark_payment_received()
        return Response({"detail": "Paiement confirmé.", "payment_received_at": req.payment_received_at})

    @action(detail=True, methods=["post"], permission_classes=[IsCourier])
    def deliver(self, request, pk=None):
        """
        POST /api/v1/services/{id}/deliver/ { "code": "4821" } — livraison terminée :
        code de remise du destinataire exigé, paiement confirmé si payé au coursier.
        """
        req = self._get_assigned(request)
        if req.status == RequestStatus.IN_PROGRESS:  # autre étape : refusée plus bas (409)
            check_delivery_code(req, request.data.get("code"))
        req.ensure_payment_collected()
        req.mark_delivered()
        return Response({"detail": "Livraison effectuée avec succès."})

    @action(detail=True, methods=["post"], url_path="photo",
            parser_classes=[MultiPartParser, FormParser])
    def photo(self, request, pk=None):
        """POST /api/v1/services/{id}/photo/ — photo facultative du colis (voir handover.py)."""
        req = self.get_object()
        upload = PhotoUploadSerializer(data=request.data)
        upload.is_valid(raise_exception=True)
        save_photo(req, request.user, upload.validated_data["kind"], upload.validated_data["photo"])
        data = self.get_serializer(req).data
        return Response({"package_photo_url": data["package_photo_url"],
                         "pickup_photo_url": data["pickup_photo_url"]})

    def _get_assigned(self, request):
        """Commande dont l'utilisateur est le coursier assigné (sinon 403)."""
        req = self.get_object()
        if req.courier is None or req.courier.user_id != request.user.id:
            raise PermissionDenied("Cette livraison ne vous est pas assignée.")
        return req


class RideRequestViewSet(ExpiresStaleRequests, CreateListRetrieveViewSet):
    """
    Demandes de course / transport de personnes.
    - Client : crée, consulte, annule, note
    - Coursier (course à moto) ou chauffeur (chauffeur privé, location) :
      consulte, accepte, démarre, termine
    """
    serializer_class = RideRequestSerializer
    permission_classes = [IsAuthenticated]
    filter_backends = [DjangoFilterBackend, filters.OrderingFilter]
    filterset_fields = ["status"]
    ordering_fields = ["created_at"]
    ordering = ["-created_at"]

    def get_throttles(self):
        if self.action == "create":
            return [ServiceCreateThrottle()]
        return super().get_throttles()

    def get_queryset(self):
        user = self.request.user
        if user.is_staff:
            return RideRequest.objects.select_related("client", "driver__user", "courier__user").all()
        if user.user_type in ("courier", "driver"):
            is_courier = user.user_type == "courier"
            mine = RideRequest.objects.filter(**{"courier__user" if is_courier else "driver__user": user})
            if self.action == "list":
                return mine  # « Mes courses » : uniquement les siennes
            kind = MOTO_RIDES if is_courier else ~MOTO_RIDES
            pending = RideRequest.objects.filter(kind, status=RideStatus.PENDING)
            pending = pending.filter(open_to(ride_worker(user)))
            return mine | review_access.same_side(pending, user)
        return RideRequest.objects.select_related("driver__user", "courier__user").filter(client=user)

    def get_permissions(self):
        if self.action == "create":
            return [IsClient()]
        return [IsAuthenticated()]

    def _get_assigned(self, request):
        """Course dont l'utilisateur est le coursier ou chauffeur assigné (sinon 403)."""
        ride = self.get_object()
        if ride.worker is None or ride.worker.user_id != request.user.id:
            raise PermissionDenied("Cette course ne vous est pas assignée.")
        return ride

    def _worker_or_403(self, request):
        worker = ride_worker(request.user)
        if worker is None:
            raise PermissionDenied("Profil coursier ou chauffeur introuvable. Contactez le support.")
        return worker

    @action(detail=False, methods=["get"], permission_classes=[IsCourierOrDriver])
    def available(self, request):
        """
        GET /api/v1/rides/available/ — courses en attente pour CE travailleur :
        courses à moto pour un coursier (dans son rayon, élargi avec le temps),
        chauffeur privé et location avec chauffeur pour un chauffeur.
        """
        worker = self._worker_or_403(request)
        worker.ensure_can_work()  # pas de demandes clients pour un compte non validé
        if worker.active_job() is not None:
            return Response([])  # une seule mission à la fois
        is_courier = request.user.user_type == "courier"
        qs = RideRequest.objects.filter(
            MOTO_RIDES if is_courier else ~MOTO_RIDES, open_to(worker), status=RideStatus.PENDING,
        ).select_related("client")
        qs = review_access.same_side(qs, request.user)  # comptes d'examen à part
        # Coursier : rayon de diffusion (la course qui lui est adressée reste visible) ;
        # chauffeur : toutes les courses qui lui sont ouvertes, comme avant
        rides = nearby_pending(qs, worker, direct_to_me=lambda r: r.preferred_courier_id == worker.pk) \
            if is_courier else list(qs)
        return Response(self.get_serializer(rides, many=True).data)

    @action(detail=True, methods=["post"], permission_classes=[IsCourierOrDriver])
    def accept(self, request, pk=None):
        ride = self.get_object()
        if ride.status != RideStatus.PENDING:
            return Response({"detail": "Course non disponible."}, status=status.HTTP_400_BAD_REQUEST)
        worker = self._worker_or_403(request)
        worker.ensure_can_work()
        ride.accept(worker)
        return Response(self.get_serializer(ride).data)

    @action(detail=True, methods=["post"], permission_classes=[IsCourierOrDriver])
    def start(self, request, pk=None):
        ride = self._get_assigned(request)
        ride.start()
        return Response({"detail": "Course démarrée."})

    @action(detail=True, methods=["post"], permission_classes=[IsCourierOrDriver])
    def complete(self, request, pk=None):
        ride = self._get_assigned(request)
        ride.complete()
        return Response({"detail": "Course terminée."})

    @action(detail=True, methods=["post"], permission_classes=[IsClient])
    def cancel(self, request, pk=None):
        ride = self.get_object()
        if ride.client != request.user:
            return Response({"detail": "Non autorisé."}, status=status.HTTP_403_FORBIDDEN)
        if ride.status not in (RideStatus.PENDING, RideStatus.ACCEPTED):
            return Response({"detail": "Impossible d'annuler."}, status=status.HTTP_400_BAD_REQUEST)
        ride.cancel()
        return Response({"detail": "Course annulée."})

    @action(detail=True, methods=["post"], permission_classes=[IsClient])
    def rate(self, request, pk=None):
        ride = self.get_object()
        if ride.client != request.user:
            return Response({"detail": "Non autorisé."}, status=status.HTTP_403_FORBIDDEN)
        if ride.status != RideStatus.COMPLETED:
            return Response({"detail": "Course non terminée."}, status=status.HTTP_400_BAD_REQUEST)
        serializer = RatingSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        ride.client_rating = serializer.validated_data["rating"]
        ride.client_review = serializer.validated_data.get("review", "")
        ride.save(update_fields=["client_rating", "client_review"])
        if ride.worker:
            update_worker_rating(ride.worker)
        return Response({"detail": "Merci pour votre évaluation."})

    @action(detail=True, methods=["post"], permission_classes=[IsClient])
    def tip(self, request, pk=None):
        """POST /api/v1/rides/{id}/tip/ — pourboire (100 % pour le coursier ou chauffeur)."""
        from django.db.models import F

        ride = self.get_object()
        if ride.client != request.user:
            return Response({"detail": "Non autorisé."}, status=status.HTTP_403_FORBIDDEN)
        if ride.status != RideStatus.COMPLETED:
            return Response(
                {"detail": "Le pourboire n'est possible qu'après la course."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = TipSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        amount = serializer.validated_data["amount"]

        delta = amount - ride.tip_amount
        ride.tip_amount = amount
        ride.save(update_fields=["tip_amount", "updated_at"])
        # Répercuter sur le gain du coursier ou chauffeur (sans commission sur le pourboire)
        ride.earning_model().objects.filter(ride_request=ride).update(
            gross_amount=F("gross_amount") + delta,
            net_amount=F("net_amount") + delta,
        )
        return Response({"detail": "Pourboire enregistré. Merci !", "tip_amount": amount})
