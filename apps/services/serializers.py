from django.conf import settings
from rest_framework import serializers
from django.contrib.gis.geos import Point
from .handover import photo_url
from .models import ServiceRequest, RideRequest, Message, Zone

# Zone de service (Bamako et environs, avec marge). Surchargeable via settings.
# Empêche les coordonnées (0,0) ou hors zone qui produisent des prix aberrants.
SERVICE_AREA_BOUNDS = getattr(settings, "SERVICE_AREA_BOUNDS", {
    "lat_min": 12.30, "lat_max": 13.00,
    "lng_min": -8.40, "lng_max": -7.60,
})


class PointField(serializers.Field):
    """Sérialise/désérialise un Point GIS en {lat, lng}."""
    def to_representation(self, value):
        if value:
            return {"lat": value.y, "lng": value.x}
        return None

    def to_internal_value(self, data):
        try:
            lat, lng = float(data["lat"]), float(data["lng"])
        except (KeyError, TypeError, ValueError):
            raise serializers.ValidationError("Format attendu: {lat: ..., lng: ...}")
        b = SERVICE_AREA_BOUNDS
        if not (b["lat_min"] <= lat <= b["lat_max"] and b["lng_min"] <= lng <= b["lng_max"]):
            raise serializers.ValidationError(
                "Position invalide ou hors de la zone de service. "
                "Utilisez votre position actuelle ou choisissez un quartier."
            )
        return Point(lng, lat, srid=4326)


ACTIVE_MISSION = ("accepted", "pickup", "in_progress", "driver_arriving")


def client_phone_for(serializer, obj, worker):
    """
    Numéro du client : pour lui-même, le staff, et le travailleur assigné tant
    que la mission dure (pour l'appeler) ; plus après, ni pour les autres.
    """
    user = getattr(serializer.context.get("request"), "user", None)
    if user is None:
        return None
    if user.is_staff or obj.client_id == user.id:
        return obj.client.phone
    if worker is not None and worker.user_id == user.id and obj.status in ACTIVE_MISSION:
        return obj.client.phone
    return None


def hide_client_details(serializer, obj, data, worker, fields):
    """
    Coordonnées du client masquées pour un coursier/chauffeur qui n'a pas
    (encore) accepté la commande : il voit le trajet et le prix, pas les
    noms ni les numéros de téléphone.
    """
    user = getattr(serializer.context.get("request"), "user", None)
    if user is None or user.is_staff or obj.client_id == user.id:
        return data
    if worker is not None and worker.user_id == user.id:
        return data
    for field in fields:
        data[field] = None
    return data


class ServiceRequestSerializer(serializers.ModelSerializer):
    pickup_location = PointField()
    delivery_location = PointField()
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    client_name = serializers.CharField(source="client.get_full_name", read_only=True)
    client_phone = serializers.SerializerMethodField()
    courier_name = serializers.SerializerMethodField()
    # P2 : infos coursier attendues par l'app mobile (suivi carte, appel, profil)
    courier_rating = serializers.SerializerMethodField()
    courier_phone = serializers.SerializerMethodField()
    courier_vehicle = serializers.SerializerMethodField()
    courier_location = serializers.SerializerMethodField()
    # Paiement direct au coursier : où envoyer l'argent (visible après acceptation)
    courier_momo = serializers.SerializerMethodField()
    # Messages reçus pas encore lus (pastille sur le bouton « Message »)
    unread_messages = serializers.SerializerMethodField()
    # Photos facultatives du colis (client à la commande, coursier au retrait)
    package_photo_url = serializers.SerializerMethodField()
    pickup_photo_url = serializers.SerializerMethodField()

    class Meta:
        model = ServiceRequest
        fields = [
            "id", "client_name", "client_phone", "courier", "courier_name",
            "courier_rating", "courier_phone", "courier_vehicle", "courier_location",
            "pickup_address", "pickup_location", "pickup_contact_name", "pickup_contact_phone", "pickup_instructions",
            "delivery_address", "delivery_location", "delivery_contact_name", "delivery_contact_phone", "delivery_instructions",
            "package_description", "package_size", "is_fragile", "estimated_weight_kg",
            "estimated_price", "final_price", "distance_km", "tip_amount",
            "assignment_type", "broadcast_radius_km", "preferred_courier", "payment_method",
            "payment_received_at", "courier_momo",
            "status", "status_display",
            "accepted_at", "picked_up_at", "delivered_at", "cancelled_at",
            "client_rating", "client_review", "created_at", "unread_messages",
            "package_photo_url", "pickup_photo_url", "delivery_code",
        ]
        read_only_fields = [
            "id", "status", "courier",
            # P1 : le tarif et la distance sont calculés côté serveur
            "estimated_price", "final_price", "distance_km", "tip_amount", "payment_received_at",
            "accepted_at", "picked_up_at", "delivered_at", "cancelled_at", "created_at",
            "delivery_code",
        ]

    PRIVATE_FIELDS = (
        "client_name", "pickup_contact_name", "pickup_contact_phone",
        "delivery_contact_name", "delivery_contact_phone",
    )

    def to_representation(self, obj):
        data = super().to_representation(obj)
        # Code de remise : le client (qui le transmet au destinataire) et le staff,
        # jamais le coursier — sinon il pourrait terminer la livraison sans remettre le colis
        user = getattr(self.context.get("request"), "user", None)
        if user is None or not (user.is_staff or obj.client_id == user.id):
            data.pop("delivery_code", None)
        return hide_client_details(self, obj, data, obj.courier, self.PRIVATE_FIELDS)

    def get_client_phone(self, obj):
        return client_phone_for(self, obj, obj.courier)

    def get_package_photo_url(self, obj):
        return photo_url(self, obj.package_photo)

    def get_pickup_photo_url(self, obj):
        return photo_url(self, obj.pickup_photo)

    def get_courier_momo(self, obj):
        c = obj.courier
        if obj.payment_method != "momo_courier" or not c or not c.has_verified_momo:
            return None
        return {
            "provider": c.momo_provider,
            "provider_label": c.get_momo_provider_display(),
            "phone": c.momo_phone,
            "holder": c.user.get_full_name(),
        }

    def get_courier_name(self, obj):
        if obj.courier:
            return obj.courier.user.get_full_name()
        return None

    def get_courier_rating(self, obj):
        if obj.courier and obj.courier.rating is not None:
            return float(obj.courier.rating)
        return None

    def get_courier_phone(self, obj):
        return obj.courier.user.phone if obj.courier else None

    def get_courier_vehicle(self, obj):
        if not obj.courier:
            return None
        c = obj.courier
        parts = [
            c.vehicle_brand or None,
            c.vehicle_model or None,
            f"Plaque {c.vehicle_plate}" if c.vehicle_plate and not c.vehicle_plate.startswith("TMP-") else None,
            c.vehicle_color or None,
        ]
        label = " · ".join(p for p in parts if p)
        return label or None

    def get_unread_messages(self, obj) -> int:
        request = self.context.get("request")
        if request is None or not obj.courier_id or obj.status in ("delivered", "cancelled"):
            return 0  # pas de fil possible (ou terminé) : pas de requête inutile
        return obj.messages.filter(read_at__isnull=True).exclude(sender_id=request.user.pk).count()

    def get_courier_location(self, obj):
        loc = obj.courier.last_known_location if obj.courier else None
        if loc:
            return {"lat": loc.y, "lng": loc.x}
        return None

    def validate_payment_method(self, value):
        from apps.payments.methods import is_enabled
        if not is_enabled(value):
            raise serializers.ValidationError(
                "Ce moyen de paiement n'est pas encore disponible. Choisissez « Espèces »."
            )
        return value

    def validate(self, data):
        # En attribution directe, le coursier choisi est obligatoire
        if data.get("assignment_type") == "direct" and not data.get("preferred_courier"):
            raise serializers.ValidationError(
                {"preferred_courier": "Requis en attribution directe."}
            )
        preferred = data.get("preferred_courier")
        if data.get("payment_method") == "momo_courier" and preferred and not preferred.has_verified_momo:
            raise serializers.ValidationError(
                {"payment_method": "Ce coursier n'accepte pas encore le Mobile Money. Choisissez « Espèces »."}
            )
        return data

    def create(self, validated_data):
        from .pricing import compute_distance_km, compute_delivery_price, snap_to_zone

        validated_data["client"] = self.context["request"].user
        # P1 : distance et tarif calculés côté serveur (source de vérité)
        pickup = validated_data.get("pickup_location")
        delivery = validated_data.get("delivery_location")
        if pickup and delivery:
            distance = compute_distance_km(pickup, delivery)
            validated_data["distance_km"] = distance
            validated_data["estimated_price"] = compute_delivery_price(distance)
            # P4 : rattachement aux quartiers pour les statistiques
            validated_data["pickup_zone"] = snap_to_zone(pickup)
            validated_data["delivery_zone"] = snap_to_zone(delivery)
        return super().create(validated_data)


class ServiceRequestStatusSerializer(serializers.ModelSerializer):
    """Serializer léger pour les mises à jour de statut."""
    class Meta:
        model = ServiceRequest
        fields = ["id", "status", "cancellation_reason", "cancellation_note"]
        read_only_fields = ["id", "status"]


class RideRequestSerializer(serializers.ModelSerializer):
    pickup_location = PointField()
    dropoff_location = PointField()
    status_display = serializers.CharField(source="get_status_display", read_only=True)
    client_name = serializers.CharField(source="client.get_full_name", read_only=True)
    client_phone = serializers.SerializerMethodField()
    # Infos du travailleur assigné (coursier pour une course à moto, sinon
    # chauffeur) : champs « driver_* » attendus par l'app du client
    driver_name = serializers.SerializerMethodField()
    driver_rating = serializers.SerializerMethodField()
    driver_phone = serializers.SerializerMethodField()
    driver_vehicle = serializers.SerializerMethodField()
    driver_location = serializers.SerializerMethodField()

    class Meta:
        model = RideRequest
        fields = [
            "id", "client_name", "client_phone", "driver", "courier", "driver_name", "fleet_rental",
            "driver_rating", "driver_phone", "driver_vehicle", "driver_location",
            "pickup_address", "pickup_location",
            "dropoff_address", "dropoff_location",
            "passenger_count", "client_has_own_vehicle", "special_instructions",
            "broadcast_radius_km", "preferred_courier", "preferred_driver",
            "estimated_price", "final_price", "distance_km", "duration_minutes", "tip_amount",
            "status", "status_display",
            "accepted_at", "started_at", "completed_at", "cancelled_at",
            "client_rating", "client_review", "created_at",
        ]
        read_only_fields = [
            "id", "status", "driver", "courier", "estimated_price", "final_price", "distance_km", "tip_amount",
            "accepted_at", "started_at", "completed_at", "cancelled_at", "created_at",
        ]

    def to_representation(self, obj):
        data = super().to_representation(obj)
        return hide_client_details(self, obj, data, obj.worker, ("client_name",))

    def get_client_phone(self, obj):
        return client_phone_for(self, obj, obj.worker)

    def get_driver_name(self, obj):
        return obj.worker.user.get_full_name() if obj.worker else None

    def get_driver_rating(self, obj):
        if obj.worker and obj.worker.rating is not None:
            return float(obj.worker.rating)
        return None

    def get_driver_phone(self, obj):
        return obj.worker.user.phone if obj.worker else None

    def get_driver_vehicle(self, obj):
        if not obj.worker:
            return None
        d = obj.worker
        parts = [
            d.vehicle_brand or None,
            d.vehicle_model or None,
            f"Plaque {d.vehicle_plate}" if d.vehicle_plate and not d.vehicle_plate.startswith("TMP-") else None,
            d.vehicle_color or None,
        ]
        label = " · ".join(p for p in parts if p)
        return label or None

    def get_driver_location(self, obj):
        loc = obj.worker.last_known_location if obj.worker else None
        if loc:
            return {"lat": loc.y, "lng": loc.x}
        return None

    def validate(self, data):
        # Course à moto → coursier ; chauffeur privé ou location → chauffeur
        for_courier = not data.get("client_has_own_vehicle") and not data.get("fleet_rental")
        if data.get("preferred_driver") and for_courier:
            raise serializers.ValidationError({"preferred_driver": "Une course à moto est attribuée à un coursier."})
        if data.get("preferred_courier") and not for_courier:
            raise serializers.ValidationError({"preferred_courier": "Cette course est attribuée à un chauffeur."})
        radius = data.get("broadcast_radius_km")
        if radius is not None and not 1 <= radius <= 20:
            raise serializers.ValidationError({"broadcast_radius_km": "Entre 1 et 20 km."})
        return data

    def create(self, validated_data):
        from .pricing import compute_distance_km, compute_ride_price, snap_to_zone

        validated_data["client"] = self.context["request"].user
        # Distance et tarif calculés côté serveur (source de vérité)
        pickup = validated_data.get("pickup_location")
        dropoff = validated_data.get("dropoff_location")
        if pickup and dropoff:
            distance = compute_distance_km(pickup, dropoff)
            validated_data["distance_km"] = distance
            validated_data["estimated_price"] = compute_ride_price(distance)
            # P4 : rattachement aux quartiers pour les statistiques
            validated_data["pickup_zone"] = snap_to_zone(pickup)
            validated_data["dropoff_zone"] = snap_to_zone(dropoff)
        return super().create(validated_data)


class ZoneSerializer(serializers.ModelSerializer):
    """Quartier de Bamako avec son centre {lat, lng}."""
    center = PointField(read_only=True)

    class Meta:
        model = Zone
        fields = ["id", "name", "commune", "center"]


class QuoteRequestSerializer(serializers.Serializer):
    """Entrée du endpoint /quote/ : deux points + type de service."""
    pickup = PointField()
    delivery = PointField()
    kind = serializers.ChoiceField(choices=["delivery", "ride"], default="delivery")


class RatingSerializer(serializers.Serializer):
    rating = serializers.IntegerField(min_value=1, max_value=5)
    review = serializers.CharField(required=False, allow_blank=True)


class TipSerializer(serializers.Serializer):
    """P4 : pourboire du client (100 % reversé au travailleur)."""
    amount = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=100, max_value=25000
    )


class MessageSerializer(serializers.ModelSerializer):
    """F3 : message du chat client ↔ coursier."""
    sender_name = serializers.CharField(source="sender.get_full_name", read_only=True)

    class Meta:
        model = Message
        fields = ["id", "sender", "sender_name", "body", "read_at", "created_at"]
        read_only_fields = ["id", "sender", "sender_name", "read_at", "created_at"]
