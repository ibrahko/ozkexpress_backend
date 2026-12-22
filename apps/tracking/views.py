from datetime import timedelta

from rest_framework import generics
from rest_framework.permissions import BasePermission
from rest_framework.response import Response
from rest_framework import serializers as drf_serializers
from core.permissions import IsCourierOrDriver
from core.throttles import CourierLocationThrottle
from .models import LocationHistory


class IsClientOrStaff(BasePermission):
    def has_permission(self, request, view):
        user = request.user
        return user.is_authenticated and (user.user_type == "client" or user.is_staff)


class LocationUpdateSerializer(drf_serializers.Serializer):
    lat = drf_serializers.FloatField()
    lng = drf_serializers.FloatField()
    speed_kmh = drf_serializers.FloatField(required=False)
    heading = drf_serializers.FloatField(required=False)
    request_id = drf_serializers.UUIDField(required=False)


class LocationUpdateView(generics.GenericAPIView):
    """
    POST /api/v1/tracking/location/
    Fallback REST pour la mise à jour GPS (si WebSocket indisponible).
    """
    serializer_class = LocationUpdateSerializer
    permission_classes = [IsCourierOrDriver]
    throttle_classes = [CourierLocationThrottle]

    def post(self, request):
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        from django.contrib.gis.geos import Point
        user = request.user
        lat = data["lat"]
        lng = data["lng"]

        # Mettre à jour la position du profil
        if user.user_type == "courier":
            try:
                user.courier_profile.update_location(lat, lng)
            except Exception:
                pass
        elif user.user_type == "driver":
            try:
                user.driver_profile.update_location(lat, lng)
            except Exception:
                pass

        # Enregistrer l'historique
        LocationHistory.objects.create(
            worker_user=user,
            location=Point(lng, lat, srid=4326),
            speed_kmh=data.get("speed_kmh"),
            heading=data.get("heading"),
        )

        return Response({"detail": "Position mise à jour."})


def public_name(user, fallback):
    """Prénom + initiale du nom : jamais le numéro de téléphone."""
    if not user.first_name:
        return fallback
    initial = f" {user.last_name[0]}." if user.last_name else ""
    return f"{user.first_name}{initial}"


class NearbyWorkersView(generics.GenericAPIView):
    """
    GET /api/v1/tracking/nearby/?lat=12.64&lng=-8.00&type=courier&radius=5
    Travailleurs disponibles autour d'un point, pour la carte du client.
    Réservé aux clients et au staff ; rayon plafonné (NEARBY_MAX_RADIUS_KM) ;
    seulement les positions récentes (NEARBY_LOCATION_MAX_AGE_MINUTES) ;
    position arrondie à environ 100 m ; `id` = identifiant du coursier/chauffeur
    (celui qu'attend `preferred_courier` en attribution directe).
    """
    permission_classes = [IsClientOrStaff]

    def get(self, request):
        from django.conf import settings
        from django.contrib.gis.geos import Point
        from django.contrib.gis.measure import D
        from django.utils import timezone
        from apps.couriers.models import Courier
        from apps.drivers.models import Driver

        try:
            lat = float(request.query_params["lat"])
            lng = float(request.query_params["lng"])
            radius_km = float(request.query_params.get("radius", 5))
        except (KeyError, ValueError):
            return Response({"detail": "Paramètres lat, lng (et radius) numériques requis."}, status=400)
        radius_km = max(0.1, min(radius_km, settings.NEARBY_MAX_RADIUS_KM))

        is_driver = request.query_params.get("type", "courier") == "driver"
        model, label = (Driver, "Chauffeur") if is_driver else (Courier, "Coursier")
        point = Point(lng, lat, srid=4326)
        recent = timezone.now() - timedelta(minutes=settings.NEARBY_LOCATION_MAX_AGE_MINUTES)
        qs = model.objects.filter(
            is_available=True,
            last_location_update__gte=recent,  # app fermée ou sans réseau : plus affiché
            last_known_location__distance_lte=(point, D(km=radius_km)),
        ).select_related("user")

        workers = [{
            "id": str(w.id),
            "name": public_name(w.user, label),
            "lat": round(w.last_known_location.y, 3),
            "lng": round(w.last_known_location.x, 3),
            "last_update": w.last_location_update,
            "rating": float(w.rating),
        } for w in qs if w.last_known_location]
        return Response({"workers": workers, "count": len(workers)})


TRAIL_MAX_POINTS = 500


class TrailView(generics.GenericAPIView):
    """
    GET /api/v1/tracking/trail/?request_id=<uuid>
    Trajet du travailleur pour une commande (positions envoyées avec son id
    pendant la mission), du plus ancien au plus récent. Mêmes droits que le
    suivi en direct : le client, le travailleur assigné ou le staff.
    """
    def get(self, request):
        from django.db.models import Q
        from .access import can_follow, parse_id
        pk = parse_id(request.query_params.get("request_id"))
        if pk is None or not can_follow(request.user, pk):
            return Response({"detail": "Suivi non autorisé pour cette commande."}, status=403)
        recent = (
            LocationHistory.objects.filter(Q(service_request_id=pk) | Q(ride_request_id=pk))
            .order_by("-created_at").values_list("location", flat=True)[:TRAIL_MAX_POINTS]
        )
        points = [{"lat": p.y, "lng": p.x} for p in reversed(list(recent))]
        return Response({"points": points})
