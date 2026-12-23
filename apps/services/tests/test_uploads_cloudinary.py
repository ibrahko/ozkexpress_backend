"""Cloudinary refuse un envoi : message clair (503), pas d'erreur 500. Aperçu dans le back-office."""
from unittest import mock

from cloudinary.exceptions import AuthorizationRequired
from django.contrib.auth import get_user_model
from django.core.files.storage import FileSystemStorage
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.services.tests.test_handover import MEDIA, jpeg
from apps.services.tests.test_status_transitions import make_delivery
from apps.tracking.tests.test_tracking_privacy import make_client

REFUSED = AuthorizationRequired("Invalid Signature 0000. String to sign - 'timestamp=1'.")


@override_settings(MEDIA_ROOT=MEDIA)
class StorageErrorTests(TestCase):
    def test_envoi_refuse_par_cloudinary_message_clair(self):
        client_user = make_client("+22370500001")
        order = make_delivery(client_user)
        api = APIClient()
        api.force_authenticate(client_user)
        with mock.patch.object(FileSystemStorage, "save", side_effect=REFUSED):
            response = api.post(f"/api/v1/services/{order.pk}/photo/",
                                {"kind": "package", "photo": jpeg()}, format="multipart")
        self.assertEqual(response.status_code, 503)
        self.assertIn("ne peuvent pas être enregistrés", response.data["error"]["message"])
        self.assertNotIn("Signature", str(response.data))  # aucun détail technique pour l'app


class HealthPhotosTests(TestCase):
    def test_sans_cloudinary_le_controle_reste_ok(self):
        response = self.client.get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["photos"], "non configuré")


class VehicleAdminPreviewTests(TestCase):
    def test_formulaire_vehicule_avec_apercu(self):
        admin = get_user_model().objects.create_superuser(phone="+22370500009", password="x-Test-12345")
        self.client.force_login(admin)
        response = self.client.get("/admin/fleet/vehicle/add/")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-preview-for="id_photo"')
