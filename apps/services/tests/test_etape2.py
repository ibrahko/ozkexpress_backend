"""
Étape 2 : une seule mission à la fois, et expiration des demandes restées
sans preneur.
"""
from datetime import timedelta
from io import StringIO

from django.core.cache import cache
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.notifications.models import Notification
from apps.services.expiry import expire_stale_requests
from apps.services.models import (
    CancellationReason, RequestStatus, RideRequest, RideStatus, ServiceRequest,
)
from apps.services.tests.test_status_transitions import DROPOFF, PICKUP, make_courier, make_delivery
from apps.workforce.models import WorkerHasActiveJob

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def make_ride(client):
    return RideRequest.objects.create(
        client=client, pickup_address="Djélibougou", pickup_location=PICKUP,
        dropoff_address="Zone Industrielle", dropoff_location=DROPOFF,
    )


@override_settings(CACHES=LOCMEM)
class OneJobAtATimeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.api = APIClient()
        self.client_user = User.objects.create_user(phone="+22370950001", user_type="client")
        self.courier = make_courier("+22371950001", "ET-0001-MD")
        self.api.force_authenticate(self.courier.user)

    def test_deuxieme_livraison_refusee(self):
        make_delivery(self.client_user).accept(self.courier)
        second = make_delivery(self.client_user)
        res = self.api.post(f"/api/v1/services/{second.pk}/accept/")
        self.assertEqual(res.status_code, 409)
        self.assertEqual(res.json()["error"]["code"], "active_job")
        second.refresh_from_db()
        self.assertEqual(second.status, RequestStatus.PENDING)

    def test_course_en_cours_bloque_une_livraison_et_vide_la_liste(self):
        make_ride(self.client_user).accept(self.courier)
        delivery = make_delivery(self.client_user)
        with self.assertRaises(WorkerHasActiveJob):
            delivery.accept(self.courier)
        self.assertEqual(self.api.get("/api/v1/services/available/").json(), [])
        self.assertEqual(self.api.get("/api/v1/rides/available/").json(), [])

    def test_pas_hors_ligne_pendant_une_mission(self):
        self.courier.go_online()
        job = make_delivery(self.client_user)
        job.accept(self.courier)
        self.assertEqual(self.api.post("/api/v1/couriers/go_offline/").status_code, 409)
        job.cancel()
        self.assertEqual(self.api.post("/api/v1/couriers/go_offline/").status_code, 200)


@override_settings(CACHES=LOCMEM, PENDING_EXPIRY_MINUTES=15)
class ExpiryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.client_user = User.objects.create_user(phone="+22370950002", user_type="client")

    def age(self, obj, minutes):
        type(obj).objects.filter(pk=obj.pk).update(created_at=timezone.now() - timedelta(minutes=minutes))

    def test_demandes_anciennes_annulees_et_client_prevenu(self):
        old_delivery, old_ride = make_delivery(self.client_user), make_ride(self.client_user)
        recent = make_delivery(self.client_user)
        taken = make_delivery(self.client_user)
        taken.accept(make_courier("+22371950002", "ET-0002-MD"))
        for obj in (old_delivery, old_ride, taken):
            self.age(obj, 20)
        self.age(recent, 5)

        self.assertEqual(expire_stale_requests(force=True), 2)
        old_delivery.refresh_from_db(); old_ride.refresh_from_db(); recent.refresh_from_db(); taken.refresh_from_db()
        self.assertEqual((old_delivery.status, old_delivery.cancellation_reason),
                         (RequestStatus.CANCELLED, CancellationReason.EXPIRED))
        self.assertEqual(old_ride.status, RideStatus.CANCELLED)
        self.assertEqual(recent.status, RequestStatus.PENDING)
        self.assertEqual(taken.status, RequestStatus.ACCEPTED)
        self.assertEqual(Notification.objects.filter(recipient=self.client_user).count(), 2)

    def test_verifiee_au_fil_des_appels_api(self):
        old = make_delivery(self.client_user)
        self.age(old, 20)
        api = APIClient()
        api.force_authenticate(self.client_user)
        res = api.get(f"/api/v1/services/{old.pk}/")
        self.assertEqual(res.json()["status"], "cancelled")
        # Verrou de 30 s : pas de nouvelle vérification au prochain appel
        self.assertEqual(expire_stale_requests(), 0)

    def test_commande_pour_cron(self):
        old = make_ride(self.client_user)
        self.age(old, 20)
        out = StringIO()
        call_command("expire_pending_requests", stdout=out)
        self.assertIn("1 demande(s) expirée(s)", out.getvalue())
        self.assertFalse(ServiceRequest.objects.filter(status=RequestStatus.PENDING, created_at__lt=timezone.now() - timedelta(minutes=15)).exists())
