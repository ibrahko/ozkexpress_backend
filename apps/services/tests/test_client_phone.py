"""Numéro du client : visible du coursier assigné pendant la mission seulement."""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.services.tests.test_status_transitions import make_courier, make_delivery
from apps.tracking.tests.test_tracking_privacy import make_client


class ClientPhoneTests(TestCase):
    def setUp(self):
        self.client_user = make_client("+22370400001")
        self.courier = make_courier("+22371400001", "CP-0001-MD")
        self.order = make_delivery(self.client_user)

    def phone_seen_by(self, user):
        api = APIClient()
        api.force_authenticate(user)
        return api.get(f"/api/v1/services/{self.order.pk}/").data.get("client_phone")

    def test_cache_avant_acceptation(self):
        available = APIClient()
        available.force_authenticate(self.courier.user)
        offers = available.get("/api/v1/services/available/").data
        self.assertTrue(offers)
        self.assertTrue(all(not item.get("client_phone") for item in offers))

    def test_visible_du_coursier_assigne_pendant_la_mission(self):
        self.order.accept(self.courier)
        self.assertEqual(self.phone_seen_by(self.courier.user), "+22370400001")

    def test_cache_apres_la_mission(self):
        self.order.accept(self.courier)
        self.order.cancel()
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, "cancelled")
        self.assertIsNone(self.phone_seen_by(self.courier.user))

    def test_le_client_voit_son_numero(self):
        self.assertEqual(self.phone_seen_by(self.client_user), "+22370400001")
