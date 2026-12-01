"""
Urgence n°7 — données des clients et chiffre d'affaires : un coursier ne voit
que ses livraisons, ne lit pas les coordonnées d'un client avant d'avoir
accepté, et les statistiques globales sont réservées au staff.
"""
from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.services.models import AssignmentType, RideRequest
from apps.services.tests.test_status_transitions import (
    DROPOFF, PICKUP, make_courier, make_delivery, make_driver,
)

CONTACT_FIELDS = (
    "client_name", "pickup_contact_name", "pickup_contact_phone",
    "delivery_contact_name", "delivery_contact_phone",
)


def make_client(phone):
    return User.objects.create_user(phone=phone, user_type="client", first_name="Awa", last_name="Diarra")


def with_contacts(client, **kwargs):
    return make_delivery(
        client,
        pickup_contact_name="Awa Diarra", pickup_contact_phone="+22370400001",
        delivery_contact_name="Issa Koné", delivery_contact_phone="+22370400099",
        **kwargs,
    )


class CourierVisibilityTests(TestCase):
    def setUp(self):
        self.api = APIClient()
        self.client_user = make_client("+22370400001")
        self.courier = make_courier("+22371400001", "PV-0001-MD")
        self.other = make_courier("+22371400002", "PV-0002-MD")
        self.api.force_authenticate(self.courier.user)

    def test_liste_du_coursier_ne_contient_que_ses_livraisons(self):
        mine = with_contacts(self.client_user)
        mine.accept(self.courier)
        with_contacts(self.client_user)  # en attente, pas à lui
        res = self.api.get("/api/v1/services/")
        ids = [row["id"] for row in res.data["results"]]
        self.assertEqual(ids, [str(mine.pk)])

    def test_demande_en_attente_lisible_sans_les_coordonnees_du_client(self):
        pending = with_contacts(self.client_user)
        res = self.api.get(f"/api/v1/services/{pending.pk}/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["pickup_address"], "Djélibougou")
        for field in CONTACT_FIELDS:
            self.assertIsNone(res.data[field], field)

    def test_coordonnees_visibles_une_fois_la_livraison_acceptee(self):
        pending = with_contacts(self.client_user)
        res = self.api.post(f"/api/v1/services/{pending.pk}/accept/")
        self.assertEqual(res.status_code, 200, res.data)
        res = self.api.get(f"/api/v1/services/{pending.pk}/")
        self.assertEqual(res.data["delivery_contact_phone"], "+22370400099")
        self.assertEqual(res.data["client_name"], "Awa Diarra")

    def test_demande_adressee_a_un_autre_coursier_introuvable(self):
        direct = with_contacts(
            self.client_user, assignment_type=AssignmentType.DIRECT, preferred_courier=self.other,
        )
        self.assertEqual(self.api.get(f"/api/v1/services/{direct.pk}/").status_code, 404)
        self.assertEqual(self.api.post(f"/api/v1/services/{direct.pk}/accept/").status_code, 404)

    def test_le_client_voit_toujours_ses_coordonnees(self):
        pending = with_contacts(self.client_user)
        self.api.force_authenticate(self.client_user)
        res = self.api.get(f"/api/v1/services/{pending.pk}/")
        self.assertEqual(res.data["pickup_contact_phone"], "+22370400001")


class DriverVisibilityTests(TestCase):
    def test_liste_du_chauffeur_sans_les_courses_des_autres(self):
        api = APIClient()
        client_user = make_client("+22370500001")
        driver = make_driver("+22372500001", "PV-1001-MD")
        ride = RideRequest.objects.create(
            client=client_user, client_has_own_vehicle=True,  # chauffeur privé
            pickup_address="Djélibougou", pickup_location=PICKUP,
            dropoff_address="Zone Industrielle", dropoff_location=DROPOFF,
        )
        api.force_authenticate(driver.user)
        self.assertEqual(api.get("/api/v1/rides/").data["results"], [])
        res = api.get(f"/api/v1/rides/{ride.pk}/")
        self.assertEqual(res.status_code, 200)
        self.assertIsNone(res.data["client_name"])


class AnalyticsDashboardTests(TestCase):
    URL = "/api/v1/analytics/dashboard/"

    def test_statistiques_reservees_au_staff(self):
        api = APIClient()
        api.force_authenticate(make_client("+22370600001"))
        self.assertEqual(api.get(self.URL).status_code, 403)
        api.force_authenticate(make_courier("+22371600001", "PV-2001-MD").user)
        self.assertEqual(api.get(self.URL).status_code, 403)
        staff = User.objects.create_user(phone="+22370600002", user_type="client", is_staff=True)
        api.force_authenticate(staff)
        self.assertEqual(api.get(self.URL).status_code, 200)
