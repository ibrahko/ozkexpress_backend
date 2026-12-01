"""
Courses à moto : prises par les coursiers. « Chauffeur privé » (le client a
sa voiture) et location avec chauffeur restent aux chauffeurs.
"""
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.couriers.models import CourierEarning
from apps.payments.models import Wallet
from apps.services.models import RideNotForWorker, RideRequest, RideStatus
from apps.services.tests.test_status_transitions import (
    DROPOFF, PICKUP, make_courier, make_delivery, make_driver,
)
from apps.tracking.access import assigned_active_request, can_follow
from apps.workforce.models import WorkerStatus


class MotoRideTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.client_user = User.objects.create_user(phone="+22370800001", user_type="client")
        self.courier = make_courier("+22371800001", "MR-0001-MD")
        self.courier.user.first_name = "Moussa"
        self.courier.user.save()
        self.driver = make_driver("+22372800001", "MR-1001-MD")

    def make_ride(self, **extra):
        return RideRequest.objects.create(
            client=self.client_user, pickup_address="Djélibougou", pickup_location=PICKUP,
            dropoff_address="Zone Industrielle", dropoff_location=DROPOFF,
            estimated_price=Decimal("1925"), distance_km=Decimal("5.68"), **extra,
        )

    def available(self, user):
        self.api.force_authenticate(user)
        res = self.api.get("/api/v1/rides/available/")
        self.assertEqual(res.status_code, 200, res.data)
        return [row["id"] for row in res.data]

    def test_course_a_moto_proposee_aux_coursiers_seulement(self):
        moto, prive = self.make_ride(), self.make_ride(client_has_own_vehicle=True)
        self.assertEqual(self.available(self.courier.user), [str(moto.pk)])
        self.assertEqual(self.available(self.driver.user), [str(prive.pk)])

    def test_coursier_accepte_et_le_client_voit_son_coursier(self):
        ride = self.make_ride()
        self.api.force_authenticate(self.courier.user)
        res = self.api.post(f"/api/v1/rides/{ride.pk}/accept/")
        self.assertEqual(res.status_code, 200, res.data)
        ride.refresh_from_db()
        self.courier.refresh_from_db()
        self.assertEqual((ride.courier_id, ride.status), (self.courier.pk, RideStatus.ACCEPTED))
        self.assertEqual(self.courier.status, WorkerStatus.BUSY)

        self.api.force_authenticate(self.client_user)
        data = self.api.get(f"/api/v1/rides/{ride.pk}/").data
        self.assertEqual(data["driver_name"], "Moussa")
        self.assertEqual(data["driver_phone"], "+22371800001")

    def test_mauvais_travailleur_refuse(self):
        moto, prive = self.make_ride(), self.make_ride(client_has_own_vehicle=True)
        with self.assertRaises(RideNotForWorker):
            moto.accept(self.driver)
        with self.assertRaises(RideNotForWorker):
            prive.accept(self.courier)
        self.api.force_authenticate(self.driver.user)
        self.assertEqual(self.api.post(f"/api/v1/rides/{moto.pk}/accept/").status_code, 404)

    def test_course_terminee_gain_coursier_et_pourboire(self):
        ride = self.make_ride()
        self.api.force_authenticate(self.courier.user)
        self.api.post(f"/api/v1/rides/{ride.pk}/accept/")
        self.assertEqual(self.api.post(f"/api/v1/rides/{ride.pk}/start/").status_code, 200)
        self.assertEqual(self.api.post(f"/api/v1/rides/{ride.pk}/complete/").status_code, 200)

        earning = CourierEarning.objects.get(ride_request=ride)
        self.assertEqual(earning.courier, self.courier)
        self.assertEqual(earning.gross_amount, Decimal("1925"))
        # Payée en espèces au coursier : la commission devient une dette
        self.assertEqual(Wallet.objects.get(user=self.courier.user).balance, Decimal("-400"))
        self.courier.refresh_from_db()
        self.assertEqual((self.courier.status, self.courier.total_trips), (WorkerStatus.ONLINE, 1))

        self.api.force_authenticate(self.client_user)
        self.api.post(f"/api/v1/rides/{ride.pk}/tip/", {"amount": 500}, format="json")
        earning.refresh_from_db()
        self.assertAlmostEqual(float(earning.net_amount), 2025, delta=0.5)  # 1 525 + 500 de pourboire

    def test_note_du_coursier_sur_livraisons_et_courses(self):
        delivery = make_delivery(self.client_user)
        delivery.client_rating = 3
        delivery.courier = self.courier
        delivery.save()
        ride = self.make_ride()
        ride.accept(self.courier)
        ride.start()
        ride.complete()
        self.api.force_authenticate(self.client_user)
        self.api.post(f"/api/v1/rides/{ride.pk}/rate/", {"rating": 5}, format="json")
        self.courier.refresh_from_db()
        self.assertEqual(float(self.courier.rating), 4.0)

    def test_suivi_de_la_course_par_le_client_et_le_coursier(self):
        ride = self.make_ride()
        ride.accept(self.courier)
        self.assertTrue(can_follow(self.client_user, ride.pk))
        self.assertTrue(can_follow(self.courier.user, ride.pk))
        self.assertEqual(assigned_active_request(self.courier.user, ride.pk), (None, ride))
