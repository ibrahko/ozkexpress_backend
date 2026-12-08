"""
Documents des coursiers et chauffeurs : envoi depuis l'app, expiration (rappel
puis blocage), vérification par le back-office.
`manage.py test apps.workforce.tests.test_documents`
"""
import shutil
import tempfile
from datetime import timedelta
from io import BytesIO

from django.contrib.contenttypes.models import ContentType
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.notifications.models import Notification
from apps.services.tests.test_status_transitions import make_courier, make_driver
from apps.workforce.documents import remind_document_expiry
from apps.workforce.models import REQUIRED_DOCUMENTS, WorkerDocument, WorkerStatus

URL = "/api/v1/workers/me/documents/"
LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
MEDIA = tempfile.mkdtemp(prefix="ozk-docs-")


def photo(name="doc.jpg", fmt="JPEG"):
    buffer = BytesIO()
    Image.new("RGB", (40, 30), "white").save(buffer, fmt)
    return SimpleUploadedFile(name, buffer.getvalue(), content_type=f"image/{fmt.lower()}")


def day(offset):
    return timezone.localdate() + timedelta(days=offset)


def add_doc(worker, doc_type="insurance", verified=True, expires=None, **extra):
    return WorkerDocument.objects.create(
        content_type=ContentType.objects.get_for_model(worker), object_id=worker.pk,
        doc_type=doc_type, file="worker_documents/x.jpg", is_verified=verified, expires_at=expires, **extra,
    )


@override_settings(MEDIA_ROOT=MEDIA, CACHES=LOCMEM_CACHE)
class DocumentTestCase(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        self.courier = make_courier()
        self.api = APIClient()
        self.api.force_authenticate(self.courier.user)

    def upload(self, doc_type, expires=None, file=None):
        data = {"doc_type": doc_type, "file": file or photo()}
        if expires:
            data["expires_at"] = expires.isoformat()
        return self.api.post(URL, data, format="multipart")

    def state(self, response, doc_type):
        return next(d for d in response.data["documents"] if d["doc_type"] == doc_type)


class DocumentApiTests(DocumentTestCase):
    def test_les_sept_pieces_sont_exigees(self):
        response = self.api.get(URL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual([d["doc_type"] for d in response.data["documents"]], list(REQUIRED_DOCUMENTS))
        self.assertEqual({d["status"] for d in response.data["documents"]}, {"missing"})
        self.assertEqual((response.data["verified_count"], response.data["complete"]), (0, False))

    def test_envoi_d_une_photo(self):
        response = self.upload("national_id")
        self.assertEqual(response.status_code, 201)
        state = self.state(response, "national_id")
        self.assertEqual(state["status"], "pending")
        self.assertTrue(state["document"]["file_url"].startswith("/media/worker_documents/"))
        self.assertNotIn("doc", state["document"]["file_url"].rsplit("/", 1)[1])  # nom aléatoire

    def test_date_d_expiration_obligatoire(self):
        response = self.upload("insurance")
        self.assertEqual(response.status_code, 400)
        self.assertIn("expires_at", response.data["error"]["fields"])

    def test_document_deja_expire_refuse(self):
        response = self.upload("insurance", expires=day(-1))
        self.assertEqual(response.status_code, 400)
        self.assertIn("déjà expiré", response.data["error"]["message"])

    def test_pdf_ou_fichier_quelconque_refuse(self):
        fake = SimpleUploadedFile("permis.pdf", b"%PDF-1.4 faux", content_type="application/pdf")
        response = self.upload("national_id", file=fake)
        self.assertEqual(response.status_code, 400)
        self.assertIn("file", response.data["error"]["fields"])

    def test_nouvel_envoi_remplace_celui_en_attente(self):
        self.upload("photo")
        self.upload("photo")
        self.assertEqual(self.courier.documents.filter(doc_type="photo").count(), 1)

    def test_renouvellement_garde_l_ancien_document_valable(self):
        add_doc(self.courier, expires=day(5))
        response = self.upload("insurance", expires=day(370))
        state = self.state(response, "insurance")
        self.assertEqual((state["status"], state["valid_until"]), ("pending", day(5)))
        self.assertFalse(response.data["blocked"])

    def test_chauffeur_aussi(self):
        driver = make_driver()
        self.api.force_authenticate(driver.user)
        self.assertEqual(self.upload("vehicle_registration").status_code, 201)
        self.assertEqual(driver.documents.count(), 1)

    def test_client_refuse(self):
        self.api.force_authenticate(User.objects.create_user(phone="+22370000901", user_type="client"))
        self.assertEqual(self.api.get(URL).status_code, 403)


class DocumentExpiryTests(DocumentTestCase):
    def test_document_expire_bloque_le_travail(self):
        add_doc(self.courier, expires=day(-1))
        response = self.api.post("/api/v1/couriers/go_online/")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["error"]["code"], "document_expired")
        self.assertIn(f"assurance véhicule ({day(-1):%d/%m/%Y})", response.data["error"]["message"])
        self.assertTrue(self.state(self.api.get(URL), "insurance")["blocking"])

    def test_nouveau_document_verifie_debloque(self):
        add_doc(self.courier, expires=day(-1))
        add_doc(self.courier, verified=False, expires=day(365))  # envoyé, pas encore vérifié
        self.assertEqual(self.api.post("/api/v1/couriers/go_online/").status_code, 403)
        add_doc(self.courier, expires=day(365))
        self.assertEqual(self.api.post("/api/v1/couriers/go_online/").status_code, 200)

    def test_sans_date_ou_sans_document_pas_de_blocage(self):
        add_doc(self.courier, expires=None)  # vérifié avant les dates d'expiration
        self.assertEqual(self.api.post("/api/v1/couriers/go_online/").status_code, 200)

    def test_rappel_une_seule_fois_avant_l_echeance(self):
        add_doc(self.courier, expires=day(10))
        self.assertEqual(remind_document_expiry(force=True), 1)
        self.assertEqual(remind_document_expiry(force=True), 0)
        notif = Notification.objects.get(recipient=self.courier.user)
        self.assertEqual(notif.title, "Document bientôt expiré")
        self.assertEqual(notif.data["screen"], "Documents")

    def test_a_l_expiration_le_coursier_passe_hors_ligne(self):
        self.courier.go_online()
        add_doc(self.courier, expires=day(-1), expiry_notice="soon")
        self.assertEqual(remind_document_expiry(force=True), 1)
        self.courier.refresh_from_db()
        self.assertEqual(self.courier.status, WorkerStatus.OFFLINE)
        self.assertEqual(Notification.objects.get().title, "Document expiré")

    def test_document_deja_renouvele_pas_de_rappel(self):
        add_doc(self.courier, expires=day(3))
        add_doc(self.courier, expires=day(368))
        self.assertEqual(remind_document_expiry(force=True), 0)


class DocumentBackofficeTests(DocumentTestCase):
    def setUp(self):
        super().setUp()
        self.admin_user = User.objects.create_superuser(phone="+22379999997", password="test-pass-123")
        self.client.force_login(self.admin_user)

    def run_action(self, model, action, objects):
        info = (model._meta.app_label, model._meta.model_name)
        return self.client.post(reverse("admin:%s_%s_changelist" % info),
                                {"action": action, "_selected_action": [str(o.pk) for o in objects]}, follow=True)

    def test_verification_exige_la_date_d_expiration(self):
        doc = add_doc(self.courier, verified=False, expires=None)
        response = self.run_action(WorkerDocument, "verify_documents", [doc])
        doc.refresh_from_db()
        self.assertFalse(doc.is_verified)
        self.assertContains(response, "indiquez d&#x27;abord la date d&#x27;expiration")

    def test_verification_et_refus_notifies(self):
        ok = add_doc(self.courier, verified=False, expires=day(200))
        ko = add_doc(self.courier, doc_type="photo", verified=False)
        self.run_action(WorkerDocument, "verify_documents", [ok])
        self.run_action(WorkerDocument, "reject_documents", [ko])
        titles = set(Notification.objects.filter(recipient=self.courier.user).values_list("title", flat=True))
        self.assertEqual(titles, {"Document vérifié", "Document refusé"})
        ko.refresh_from_db()
        self.assertEqual(ko.verified_by, self.admin_user)

    def test_validation_sans_documents_avec_avertissement(self):
        pending = make_courier(phone="+22371000099", plate="ZZ-9999-MD", approved=False)
        add_doc(pending, doc_type="national_id")
        response = self.run_action(type(pending), "approve_workers", [pending])
        pending.refresh_from_db()
        self.assertEqual(pending.status, WorkerStatus.OFFLINE)  # validé quand même
        self.assertContains(response, "validé sans document vérifié pour : Photo d&#x27;identité, Permis")
        self.assertNotContains(response, "Carte d&#x27;identité nationale,")

    def test_fiche_coursier_et_tableau_de_bord(self):
        add_doc(self.courier, expires=day(4))
        page = self.client.get(reverse("admin:couriers_courier_change", args=[self.courier.pk]))
        self.assertContains(page, "expires_at")
        listing = self.client.get(reverse("admin:couriers_courier_changelist"))
        self.assertContains(listing, "1/7 vérifiés")
        due = self.client.get(reverse("admin:workforce_workerdocument_changelist") + "?expiry=due")
        self.assertContains(due, "Assurance véhicule")
        self.assertContains(self.client.get(reverse("admin:index")), "Documents à renouveler")
