"""Trajet d'une commande : visible du client et du coursier assigné, de personne d'autre."""
from django.contrib.gis.geos import Point
from django.test import TestCase
from rest_framework.test import APIClient

from apps.services.tests.test_status_transitions import make_courier, make_delivery
from apps.tracking.models import LocationHistory
from apps.tracking.tests.test_tracking_privacy import make_client

URL = "/api/v1/tracking/trail/"


class TrailTests(TestCase):
    def setUp(self):
        self.client_user = make_client("+22370200001")
        self.courier = make_courier("+22371200001", "TR-0101-MD")
        self.delivery = make_delivery(self.client_user)
        self.delivery.accept(self.courier)
        for lng in (-8.00, -7.99, -7.98):  # trois positions de la mission, dans l'ordre
            LocationHistory.objects.create(worker_user=self.courier.user, location=Point(lng, 12.65, srid=4326),
                                           service_request=self.delivery)
        # Position hors mission : jamais renvoyée
        LocationHistory.objects.create(worker_user=self.courier.user, location=Point(-7.5, 12.0, srid=4326))

    def get(self, user, request_id=None):
        api = APIClient()
        api.force_authenticate(user)
        return api.get(URL, {"request_id": request_id or str(self.delivery.pk)})

    def test_client_gets_mission_points_oldest_first(self):
        res = self.get(self.client_user)
        self.assertEqual(res.status_code, 200)
        self.assertEqual([p["lng"] for p in res.data["points"]], [-8.00, -7.99, -7.98])

    def test_assigned_courier_can_read(self):
        self.assertEqual(self.get(self.courier.user).status_code, 200)

    def test_stranger_and_other_courier_refused(self):
        self.assertEqual(self.get(make_client("+22370200002")).status_code, 403)
        other = make_courier("+22371200002", "TR-0102-MD")
        self.assertEqual(self.get(other.user).status_code, 403)

    def test_bad_id_refused(self):
        self.assertEqual(self.get(self.client_user, "pas-un-id").status_code, 403)
