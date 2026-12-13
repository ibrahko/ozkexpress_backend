import json
import logging
import time

from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from django.conf import settings
from django.contrib.auth.models import AnonymousUser

logger = logging.getLogger(__name__)


class TrackingConsumer(AsyncWebsocketConsumer):
    """
    WebSocket pour le tracking GPS en temps réel.

    Flux coursier/chauffeur → serveur → client:
      1. Travailleur se connecte sur /ws/tracking/
      2. Il envoie ses coordonnées GPS périodiquement
      3. Le serveur broadcast sa position à tous les clients
         qui suivent cette course (groupe "tracking_{request_id}")

    Flux client → serveur:
      1. Client se connecte sur /ws/tracking/ puis envoie
         {"type": "subscribe.tracking", "request_id": ...}
      2. Il reçoit les positions s'il est le client de la commande,
         le travailleur assigné ou un membre du staff
    """

    async def connect(self):
        self.user = self.scope.get("user")

        if not self.user or isinstance(self.user, AnonymousUser):
            await self.close(code=4001)
            return

        self.user_group = f"user_{self.user.id}"
        await self.channel_layer.group_add(self.user_group, self.channel_name)
        # Coursier/chauffeur : alerté en direct quand une demande apparaît ou disparaît
        from apps.services.dispatch import DISPATCH_KINDS, dispatch_group
        self.dispatch_group = dispatch_group(self.user.user_type) if self.user.user_type in DISPATCH_KINDS else None
        if self.dispatch_group:
            await self.channel_layer.group_add(self.dispatch_group, self.channel_name)
        await self.accept()
        logger.info("WS tracking connecté: %s", self.user.phone)

    async def disconnect(self, close_code):
        if hasattr(self, "user_group"):
            await self.channel_layer.group_discard(self.user_group, self.channel_name)
        if getattr(self, "dispatch_group", None):
            await self.channel_layer.group_discard(self.dispatch_group, self.channel_name)
        # Le statut ne change pas : une coupure réseau n'est pas un passage hors
        # ligne (l'app se reconnecte seule). Un coursier qui n'envoie plus de
        # position disparaît de la carte des clients (NEARBY_LOCATION_MAX_AGE_MINUTES).
        logger.info("WS tracking déconnecté: code=%s", close_code)

    async def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            await self.send(json.dumps({"error": "JSON invalide"}))
            return

        msg_type = data.get("type")

        if msg_type == "location.update":
            await self.handle_location_update(data)
        elif msg_type == "subscribe.tracking":
            await self.handle_subscribe(data)
        elif msg_type == "ping":
            await self.send(json.dumps({"type": "pong"}))

    async def handle_location_update(self, data):
        """
        Position GPS envoyée par un coursier ou chauffeur. Diffusée aux abonnés
        d'une commande seulement si l'expéditeur en est le travailleur assigné
        et qu'elle est en cours : personne d'autre ne peut injecter de position.
        """
        if self.user.user_type not in ("courier", "driver"):
            await self.send(json.dumps({"type": "error", "message": "Réservé aux coursiers et chauffeurs."}))
            return
        if self.too_soon():
            return  # positions trop rapprochées : ignorées sans réponse
        try:
            lat, lng = float(data.get("lat")), float(data.get("lng"))
        except (TypeError, ValueError):
            return
        speed, heading = data.get("speed"), data.get("heading")
        delivery, ride = await self.assigned_request(data.get("request_id"))

        await self.save_location(lat, lng, speed, heading, delivery, ride)
        await self.update_worker_location(self.user, lat, lng)

        request = delivery or ride
        if request is not None:
            await self.channel_layer.group_send(
                f"tracking_{request.pk}",
                {
                    "type": "location.broadcast",
                    "lat": lat,
                    "lng": lng,
                    "speed": speed,
                    "heading": heading,
                    "worker_id": str(self.user.id),
                    "worker_name": self.user.get_full_name(),
                }
            )

    def too_soon(self) -> bool:
        """Au plus une position toutes les WS_LOCATION_MIN_INTERVAL secondes par connexion."""
        now = time.monotonic()
        if now - getattr(self, "last_location_at", float("-inf")) < settings.WS_LOCATION_MIN_INTERVAL:
            return True
        self.last_location_at = now
        return False

    async def handle_subscribe(self, data):
        """Abonnement au suivi d'une commande : client de la commande, travailleur assigné ou staff."""
        from .access import parse_id
        request_id = parse_id(data.get("request_id"))  # même forme que tracking_{pk} côté diffusion
        if request_id is None or not await self.can_follow(request_id):
            await self.send(json.dumps({"type": "error", "message": "Suivi non autorisé pour cette commande."}))
            return
        await self.channel_layer.group_add(f"tracking_{request_id}", self.channel_name)
        await self.send(json.dumps({
            "type": "subscribed",
            "request_id": str(request_id),
            "message": "Abonné au tracking de cette course."
        }))

    async def notification_message(self, event):
        """Notifications (groupe user_<id>) : reçues par NotificationConsumer, ignorées ici."""

    async def requests_changed(self, event):
        """Liste des demandes disponibles modifiée : l'app la recharge."""
        await self.send(json.dumps({"type": "requests.changed"}))

    async def location_broadcast(self, event):
        """Reçoit un broadcast de position et l'envoie au client WebSocket."""
        await self.send(json.dumps({
            "type": "location.update",
            "lat": event["lat"],
            "lng": event["lng"],
            "speed": event.get("speed"),
            "heading": event.get("heading"),
            "worker_id": event["worker_id"],
            "worker_name": event["worker_name"],
        }))

    @database_sync_to_async
    def can_follow(self, request_id):
        from .access import can_follow
        return can_follow(self.user, request_id)

    @database_sync_to_async
    def assigned_request(self, request_id):
        from .access import assigned_active_request
        if not request_id:
            return None, None
        return assigned_active_request(self.user, request_id)

    @database_sync_to_async
    def save_location(self, lat, lng, speed, heading, delivery, ride):
        from django.contrib.gis.geos import Point
        from .models import LocationHistory
        LocationHistory.objects.create(
            worker_user=self.user,
            location=Point(lng, lat, srid=4326),
            speed_kmh=speed,
            heading=heading,
            service_request=delivery,
            ride_request=ride,
        )

    @database_sync_to_async
    def update_worker_location(self, user, lat, lng):
        profile = self._worker_profile(user)
        if profile is not None:
            profile.update_location(lat, lng)

    @staticmethod
    def _worker_profile(user):
        name = {"courier": "courier_profile", "driver": "driver_profile"}.get(user.user_type)
        return getattr(user, name, None) if name else None
