"""
Validation des coursiers et chauffeurs par le back-office.

Un compte « en attente » ne travaille pas : il ne se met pas en ligne, ne voit
pas les demandes des clients et n'en accepte aucune. Un passage « hors ligne »
(bouton ou déconnexion WebSocket) ne doit jamais valider le compte : seul
`approve()` le fait.
`manage.py test apps.workforce.tests.test_validation`
"""
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.accounts.services import AuthService
from apps.services.models import RequestStatus, RideRequest, RideStatus
from apps.services.tests.test_status_transitions import (
    DROPOFF, PICKUP, make_courier, make_delivery, make_driver,
)
from apps.workforce.models import WorkerPendingValidation, WorkerStatus

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def make_ride(client):
    """Course « chauffeur privé » (le client a sa voiture) : pour les chauffeurs."""
    return RideRequest.objects.create(
        client=client, client_has_own_vehicle=True,
        pickup_address="Djélibougou", pickup_location=PICKUP,
        dropoff_address="Zone Industrielle", dropoff_location=DROPOFF,
    )


@override_settings(CACHES=LOCMEM_CACHE)
class PendingCourierTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.client_user = User.objects.create_user(phone="+22370000900", user_type="client")
        self.courier = make_courier(approved=False)
        self.api.force_authenticate(self.courier.user)

    def assert_pending(self, response):
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["error"]["code"], "worker_pending")
        self.courier.refresh_from_db()
        self.assertEqual(self.courier.status, WorkerStatus.PENDING)
        self.assertFalse(self.courier.is_available)

    def test_ne_peut_pas_se_mettre_en_ligne(self):
        self.assert_pending(self.api.post("/api/v1/couriers/go_online/"))

    def test_passer_hors_ligne_ne_valide_pas_le_compte(self):
        self.assertEqual(self.api.post("/api/v1/couriers/go_offline/").status_code, 200)
        self.courier.refresh_from_db()
        self.assertEqual(self.courier.status, WorkerStatus.PENDING)
        # Chemin de la déconnexion WebSocket (TrackingConsumer.disconnect)
        self.courier.go_offline()
        self.courier.set_available()
        self.courier.refresh_from_db()
        self.assertEqual(self.courier.status, WorkerStatus.PENDING)
        self.assertFalse(self.courier.is_available)

    def test_ne_voit_pas_les_demandes_disponibles(self):
        make_delivery(self.client_user)
        self.assert_pending(self.api.get("/api/v1/services/available/"))

    def test_ne_peut_pas_accepter_une_livraison(self):
        delivery = make_delivery(self.client_user)
        self.assert_pending(self.api.post(f"/api/v1/services/{delivery.pk}/accept/"))
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, RequestStatus.PENDING)
        self.assertIsNone(delivery.courier)

    def test_le_modele_refuse_aussi_l_acceptation(self):
        delivery = make_delivery(self.client_user)
        with self.assertRaises(WorkerPendingValidation):
            delivery.accept(self.courier)
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, RequestStatus.PENDING)

    def test_la_validation_du_back_office_debloque_le_travail(self):
        self.courier.approve()
        self.assertEqual(self.api.post("/api/v1/couriers/go_online/").status_code, 200)
        delivery = make_delivery(self.client_user)
        self.assertEqual(self.api.post(f"/api/v1/services/{delivery.pk}/accept/").status_code, 200)
        delivery.refresh_from_db()
        self.assertEqual(delivery.status, RequestStatus.ACCEPTED)


@override_settings(CACHES=LOCMEM_CACHE)
class PendingDriverTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.client_user = User.objects.create_user(phone="+22370000901", user_type="client")
        self.driver = make_driver(approved=False)
        self.api.force_authenticate(self.driver.user)

    def test_chauffeur_en_attente_bloque_partout(self):
        ride = make_ride(self.client_user)
        for response in (
            self.api.post("/api/v1/drivers/go_online/"),
            self.api.get("/api/v1/rides/available/"),
            self.api.post(f"/api/v1/rides/{ride.pk}/accept/"),
        ):
            self.assertEqual(response.status_code, 403)
            self.assertEqual(response.data["error"]["code"], "worker_pending")
        ride.refresh_from_db()
        self.assertEqual(ride.status, RideStatus.PENDING)
        self.driver.refresh_from_db()
        self.assertEqual(self.driver.status, WorkerStatus.PENDING)

    def test_chauffeur_valide_peut_travailler(self):
        self.driver.approve()
        ride = make_ride(self.client_user)
        self.assertEqual(self.api.get("/api/v1/rides/available/").status_code, 200)
        self.assertEqual(self.api.post(f"/api/v1/rides/{ride.pk}/accept/").status_code, 200)


class OtpWorkerProfileTests(TestCase):
    """Chemin utilisé par l'app mobile : inscription par OTP avec le rôle coursier."""

    def test_profil_cree_par_otp_reste_en_attente(self):
        user, created = AuthService.get_or_create_user("+22370000902", "courier")
        self.assertTrue(created)
        courier = user.courier_profile
        self.assertEqual(courier.status, WorkerStatus.PENDING)
        with self.assertRaises(WorkerPendingValidation):
            courier.go_online()
