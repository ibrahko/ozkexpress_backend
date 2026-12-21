"""
Comptes d'examen Google Play : code fixe sans SMS pour les numéros listés,
blocage après 5 erreurs, et cloisonnement complet avec les vrais comptes.
`manage.py test apps.accounts.tests.test_review_access`
"""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import OTPCode, User
from apps.services.dispatch import nearby_workers
from apps.services.models import RideRequest
from apps.services.tests.test_status_transitions import (
    DROPOFF, PICKUP, make_courier, make_delivery,
)

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
REVIEW_CLIENT, REVIEW_COURIER = "+22370999001", "+22370999002"
REVIEW = dict(
    CACHES=LOCMEM_CACHE, DEBUG=False,
    OTP_REVIEW_PHONES=["70999001", REVIEW_COURIER], OTP_REVIEW_CODE="246810",
)


@override_settings(**REVIEW)
class ReviewLoginTests(TestCase):
    def setUp(self):
        cache.clear()
        self.api = APIClient()

    def request_code(self, phone):
        return self.api.post("/api/v1/auth/otp/request/", {"phone": phone}, format="json")

    def verify(self, phone, code, user_type="client"):
        data = {"phone": phone, "code": code, "user_type": user_type}
        return self.api.post("/api/v1/auth/otp/verify/", data, format="json")

    def test_code_fixe_sans_sms_ni_credit(self):
        with mock.patch("apps.accounts.services.OTPService._deliver") as deliver, \
                mock.patch("core.sms_budget.allow_otp_sms") as budget:
            res = self.request_code(REVIEW_CLIENT)
        self.assertEqual(res.status_code, 200, res.data)
        deliver.assert_not_called()
        budget.assert_not_called()
        self.assertEqual(OTPCode.objects.get(phone=REVIEW_CLIENT).code, "246810")
        login = self.verify(REVIEW_CLIENT, "246810")
        self.assertEqual(login.status_code, 200, login.data)
        self.assertIn("access", login.data)

    def test_code_fixe_reutilisable(self):
        for _ in range(2):
            self.request_code(REVIEW_CLIENT)
            self.assertEqual(self.verify(REVIEW_CLIENT, "246810").status_code, 200)

    def test_blocage_apres_cinq_erreurs(self):
        for _ in range(5):
            self.request_code(REVIEW_CLIENT)
            self.assertEqual(self.verify(REVIEW_CLIENT, "000000").status_code, 400)
        self.request_code(REVIEW_CLIENT)
        self.assertEqual(self.verify(REVIEW_CLIENT, "246810").status_code, 400)

    def test_vrai_numero_garde_le_sms(self):
        with mock.patch("apps.accounts.services.OTPService._deliver", return_value=True) as deliver:
            self.assertEqual(self.request_code("+22370999003").status_code, 200)
        deliver.assert_called_once()
        self.assertEqual(self.verify("+22370999003", "246810").status_code, 400)

    @override_settings(OTP_REVIEW_CODE="12ab")
    def test_code_invalide_desactive_l_acces(self):
        with mock.patch("apps.accounts.services.OTPService._deliver", return_value=True) as deliver:
            self.request_code(REVIEW_CLIENT)
        deliver.assert_called_once()
        self.assertNotEqual(OTPCode.objects.get(phone=REVIEW_CLIENT).code, "12ab")


@override_settings(**REVIEW)
class ReviewSeparationTests(TestCase):
    def setUp(self):
        self.real_client = User.objects.create_user(phone="+22370700001", user_type="client")
        self.review_client = User.objects.create_user(phone=REVIEW_CLIENT, user_type="client")
        self.real_courier = make_courier("+22371700001", "LD-0001-MD")
        self.review_courier = make_courier(REVIEW_COURIER, "LD-0002-MD")
        self.real_job = make_delivery(self.real_client)
        self.review_job = make_delivery(self.review_client)

    def available(self, courier, path="/api/v1/services/available/"):
        api = APIClient()
        api.force_authenticate(courier.user)
        return {str(r["id"]) for r in api.get(path).data}

    def test_livraisons_de_chaque_cote(self):
        self.assertEqual(self.available(self.real_courier), {str(self.real_job.pk)})
        self.assertEqual(self.available(self.review_courier), {str(self.review_job.pk)})

    def test_coursier_d_examen_ne_peut_pas_accepter_une_vraie_livraison(self):
        api = APIClient()
        api.force_authenticate(self.review_courier.user)
        res = api.post(f"/api/v1/services/{self.real_job.pk}/accept/")
        self.assertEqual(res.status_code, 404)

    def test_courses_a_moto_de_chaque_cote(self):
        ride = RideRequest.objects.create(
            client=self.review_client, pickup_address="Djélibougou", pickup_location=PICKUP,
            dropoff_address="Zone Industrielle", dropoff_location=DROPOFF,
        )
        self.assertEqual(self.available(self.real_courier, "/api/v1/rides/available/"), set())
        self.assertEqual(self.available(self.review_courier, "/api/v1/rides/available/"), {str(ride.pk)})

    def test_alerte_push_de_chaque_cote(self):
        from django.utils import timezone
        from apps.workforce.models import WorkerStatus
        type(self.real_courier).objects.update(
            status=WorkerStatus.ONLINE, is_available=True,
            last_known_location=PICKUP, last_location_update=timezone.now(),
        )
        User.objects.filter(user_type="courier").update(push_token="ExponentPushToken[x]")
        self.assertEqual(list(nearby_workers(self.real_job)), [self.real_courier])
        self.assertEqual(list(nearby_workers(self.review_job)), [self.review_courier])
