"""
Retours du 22 décembre :
- courses diffusées comme les colis (rayon, ou coursier / chauffeur choisi) ;
- un nouveau message prévient l'autre participant et se compte comme non lu.
"""
from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.services.dispatch import nearby_workers
from apps.services.models import Message, RideRequest
from apps.services.tests.test_status_transitions import (
    DROPOFF, PICKUP, make_courier, make_delivery, make_driver,
)


def ride_payload(**extra):
    return {
        "pickup_address": "Djélibougou", "pickup_location": {"lat": 12.66, "lng": -7.98},
        "dropoff_address": "Zone Industrielle", "dropoff_location": {"lat": 12.62, "lng": -8.02},
        "passenger_count": 1, **extra,
    }


class RideDirectTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.client_user = User.objects.create_user(phone="+22370900001", user_type="client")
        self.chosen = make_courier("+22371900001", "DR-0001-MD")
        self.other = make_courier("+22371900002", "DR-0002-MD")
        self.driver = make_driver("+22372900001", "DR-1001-MD")

    def create(self, **extra):
        self.api.force_authenticate(self.client_user)
        return self.api.post("/api/v1/rides/", ride_payload(**extra), format="json")

    def available(self, worker):
        self.api.force_authenticate(worker.user)
        return {row["id"] for row in self.api.get("/api/v1/rides/available/").data}

    def test_course_directe_seulement_pour_le_coursier_choisi(self):
        res = self.create(preferred_courier=str(self.chosen.pk))
        self.assertEqual(res.status_code, 201, res.data)
        ride_id = res.data["id"]
        self.assertEqual(self.available(self.chosen), {ride_id})
        self.assertEqual(self.available(self.other), set())
        self.api.force_authenticate(self.other.user)
        self.assertEqual(self.api.post(f"/api/v1/rides/{ride_id}/accept/").status_code, 404)

    def test_course_diffusee_pour_tous_les_coursiers(self):
        res = self.create(broadcast_radius_km=10)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(RideRequest.objects.get(pk=res.data["id"]).broadcast_radius_km, 10)
        self.assertEqual(self.available(self.chosen), {res.data["id"]})
        self.assertEqual(self.available(self.other), {res.data["id"]})

    def test_mauvais_type_de_travailleur_refuse(self):
        self.assertEqual(self.create(preferred_driver=str(self.driver.pk)).status_code, 400)
        res = self.create(client_has_own_vehicle=True, preferred_courier=str(self.chosen.pk))
        self.assertEqual(res.status_code, 400)

    def test_rayon_hors_limites_refuse(self):
        self.assertEqual(self.create(broadcast_radius_km=50).status_code, 400)

    def test_alerte_push_pour_le_seul_choisi(self):
        ride = RideRequest.objects.create(
            client=self.client_user, pickup_address="A", pickup_location=PICKUP,
            dropoff_address="B", dropoff_location=DROPOFF, preferred_courier=self.chosen,
        )
        type(self.chosen).objects.update(status="online", is_available=True)
        User.objects.filter(user_type="courier").update(push_token="ExponentPushToken[x]")
        self.assertEqual(list(nearby_workers(ride)), [self.chosen])


class ChatNotificationTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.client_user = User.objects.create_user(phone="+22370900011", user_type="client", first_name="Awa")
        self.courier = make_courier("+22371900011", "CH-0001-MD")
        self.job = make_delivery(self.client_user)
        self.job.courier, self.job.status = self.courier, "accepted"
        self.job.save()
        User.objects.filter(pk=self.courier.user_id).update(push_token="ExponentPushToken[c]")

    def test_message_du_client_notifie_le_coursier(self):
        self.api.force_authenticate(self.client_user)
        with mock.patch("apps.notifications.push.send_push_on_commit") as push:
            res = self.api.post(f"/api/v1/services/{self.job.pk}/messages/", {"body": "J'arrive"}, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        sent = push.call_args.args[0][0]
        self.assertEqual(sent["to"], "ExponentPushToken[c]")
        self.assertEqual(sent["body"], "J'arrive")
        self.assertEqual(sent["data"], {"screen": "Chat", "request_id": str(self.job.pk), "title": "Awa"})

    def test_compteur_de_messages_non_lus(self):
        Message.objects.create(service_request=self.job, sender=self.client_user, body="Bonjour")
        self.api.force_authenticate(self.courier.user)
        self.assertEqual(self.api.get(f"/api/v1/services/{self.job.pk}/").data["unread_messages"], 1)
        self.api.get(f"/api/v1/services/{self.job.pk}/messages/")  # ouverture du fil
        self.assertEqual(self.api.get(f"/api/v1/services/{self.job.pk}/").data["unread_messages"], 0)
        self.api.force_authenticate(self.client_user)  # ses propres messages ne comptent pas
        self.assertEqual(self.api.get(f"/api/v1/services/{self.job.pk}/").data["unread_messages"], 0)
