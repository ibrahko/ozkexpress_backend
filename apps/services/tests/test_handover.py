"""Remise du colis : code de remise exigé pour « Livré », photos facultatives."""
import io
import shutil
import tempfile

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient

from apps.services.models import RequestStatus, ServiceRequest
from apps.services.tests.test_status_transitions import make_courier, make_delivery
from apps.tracking.tests.test_tracking_privacy import make_client

MEDIA = tempfile.mkdtemp()


def jpeg(name="colis.jpg"):
    buffer = io.BytesIO()
    Image.new("RGB", (12, 12), "orange").save(buffer, "JPEG")
    return SimpleUploadedFile(name, buffer.getvalue(), content_type="image/jpeg")


@override_settings(MEDIA_ROOT=MEDIA)
class HandoverTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        cache.clear()
        self.client_user = make_client("+22370300001")
        self.courier = make_courier("+22371300001", "HO-0001-MD")
        self.order = make_delivery(self.client_user)

    def as_user(self, user):
        api = APIClient()
        api.force_authenticate(user)
        return api

    def bring_to_door(self):
        """Coursier assigné, colis récupéré, paiement en espèces reçu."""
        self.order.accept(self.courier)
        self.order.mark_pickup()
        self.order.mark_in_progress()
        api = self.as_user(self.courier.user)
        self.assertEqual(api.post(f"/api/v1/services/{self.order.pk}/payment_received/").status_code, 200)
        return api

    def deliver(self, api, code=None):
        data = {} if code is None else {"code": code}
        return api.post(f"/api/v1/services/{self.order.pk}/deliver/", data, format="json")

    # ── Code de remise ──
    def test_code_de_4_chiffres_cree_avec_la_demande(self):
        self.assertRegex(self.order.delivery_code, r"^\d{4}$")

    def test_le_client_voit_le_code_pas_le_coursier(self):
        self.assertEqual(self.as_user(self.client_user).get(f"/api/v1/services/{self.order.pk}/")
                         .data["delivery_code"], self.order.delivery_code)
        self.order.accept(self.courier)
        data = self.as_user(self.courier.user).get(f"/api/v1/services/{self.order.pk}/").data
        self.assertNotIn("delivery_code", data)

    def test_le_code_n_apparait_pas_dans_les_demandes_proposees(self):
        available = self.as_user(self.courier.user).get("/api/v1/services/available/").data
        self.assertTrue(available)
        self.assertTrue(all("delivery_code" not in item for item in available))

    def test_livraison_refusee_sans_code_ou_avec_un_faux_code(self):
        api = self.bring_to_door()
        self.assertEqual(self.deliver(api).status_code, 400)
        wrong = "0000" if self.order.delivery_code != "0000" else "1111"
        response = self.deliver(api, wrong)
        self.assertEqual(response.status_code, 400)
        self.assertIn("Encore 4 essai", str(response.data))
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, RequestStatus.IN_PROGRESS)

    def test_bon_code_livraison_terminee(self):
        api = self.bring_to_door()
        self.assertEqual(self.deliver(api, self.order.delivery_code).status_code, 200)
        self.order.refresh_from_db()
        self.assertEqual(self.order.status, RequestStatus.DELIVERED)

    def test_cinq_faux_codes_bloquent_meme_le_bon(self):
        api = self.bring_to_door()
        wrong = "0000" if self.order.delivery_code != "0000" else "1111"
        for _ in range(5):
            self.deliver(api, wrong)
        response = self.deliver(api, self.order.delivery_code)
        self.assertEqual(response.status_code, 400)
        self.assertIn("30 minutes", str(response.data))

    def test_ancienne_livraison_sans_code_reste_livrable(self):
        ServiceRequest.objects.filter(pk=self.order.pk).update(delivery_code="")
        self.order.refresh_from_db()
        self.assertEqual(self.deliver(self.bring_to_door()).status_code, 200)

    # ── Photos facultatives ──
    def upload(self, user, kind):
        return self.as_user(user).post(f"/api/v1/services/{self.order.pk}/photo/",
                                       {"kind": kind, "photo": jpeg()}, format="multipart")

    def test_le_client_photographie_le_colis(self):
        response = self.upload(self.client_user, "package")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.data["package_photo_url"].endswith(".jpg"))

    def test_le_coursier_photographie_au_retrait_et_le_client_la_voit(self):
        self.order.accept(self.courier)
        self.assertEqual(self.upload(self.courier.user, "pickup").status_code, 200)
        data = self.as_user(self.client_user).get(f"/api/v1/services/{self.order.pk}/").data
        self.assertIsNotNone(data["pickup_photo_url"])

    def test_chacun_sa_photo(self):
        self.order.accept(self.courier)
        self.assertEqual(self.upload(self.courier.user, "package").status_code, 403)
        self.assertEqual(self.upload(self.client_user, "pickup").status_code, 403)
        self.assertEqual(self.upload(make_client("+22370300002"), "package").status_code, 404)

    def test_pas_de_photo_apres_la_livraison(self):
        api = self.bring_to_door()
        self.deliver(api, self.order.delivery_code)
        self.assertEqual(self.upload(self.courier.user, "pickup").status_code, 403)

    def test_fichier_qui_n_est_pas_une_photo_refuse(self):
        fake = SimpleUploadedFile("colis.jpg", b"pas une image", content_type="image/jpeg")
        response = self.as_user(self.client_user).post(
            f"/api/v1/services/{self.order.pk}/photo/", {"kind": "package", "photo": fake}, format="multipart")
        self.assertEqual(response.status_code, 400)
