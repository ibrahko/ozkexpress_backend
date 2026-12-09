"""
Site public : pages, lien Android (Google Play, APK ou « bientôt »), demande de
suppression de compte vérifiée par SMS et suppression par le back-office.
`manage.py test apps.website`
"""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse

from apps.accounts.deletion import delete_account
from apps.accounts.models import AccountDeletionRequest, OTPCode, User
from apps.accounts.services import OTPService
from apps.services.models import RequestStatus
from apps.services.tests.test_status_transitions import make_courier, make_delivery
from apps.workforce.tests.test_documents import add_doc
from core.exceptions import BusinessLogicError

APK = "https://exemple.ml/ozkexpress-1.0.0.apk"
PLAY = "https://play.google.com/store/apps/details?id=com.papusko03.OzkExpressApp"
DELETE_URL = "/supprimer-mon-compte/"


@override_settings(APP_ANDROID_APK_URL="", APP_PLAY_STORE_URL="", SITE_WHATSAPP_NUMBER="+223 70 00 00 00")
class PublicPagesTests(TestCase):
    def test_toutes_les_pages_repondent(self):
        for name in ["home", "download", "privacy", "terms", "delete-account"]:
            response = self.client.get(reverse(f"website:{name}"))
            self.assertEqual(response.status_code, 200, name)
            self.assertContains(response, "https://wa.me/22370000000")
        self.assertContains(self.client.get("/robots.txt"), "Disallow: /admin/")
        self.assertContains(self.client.get("/sitemap.xml"), "/confidentialite/")

    def test_avant_l_apk_bientot(self):
        self.assertContains(self.client.get("/"), "Bientôt sur Android")
        self.assertRedirects(self.client.get("/telecharger/android/"), "/telecharger/")

    @override_settings(APP_ANDROID_APK_URL=APK, APP_ANDROID_VERSION="1.0.0")
    def test_apk_en_attendant_google_play(self):
        home = self.client.get("/")
        self.assertContains(home, 'href="/telecharger/android/"')
        self.assertContains(home, "Fichier APK, version 1.0.0")
        self.assertContains(self.client.get("/telecharger/"), "<svg")  # QR code
        response = self.client.get("/telecharger/android/")
        self.assertEqual((response.status_code, response["Location"]), (302, APK))

    @override_settings(APP_ANDROID_APK_URL=APK, APP_PLAY_STORE_URL=PLAY)
    def test_google_play_remplace_l_apk(self):
        self.assertContains(self.client.get("/"), PLAY)
        self.assertNotContains(self.client.get("/"), "Fichier APK")
        self.assertEqual(self.client.get("/telecharger/android/")["Location"], PLAY)

    def test_iphone_prevenu(self):
        response = self.client.get("/", HTTP_USER_AGENT="Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)")
        self.assertContains(response, "arrive bientôt sur l’App Store")


@override_settings(DEBUG=False)
@mock.patch.object(OTPService, "_deliver", return_value=True)
class DeleteAccountPageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.user = User.objects.create_user(phone="+22376123456", user_type="client")

    def send(self, phone="76 12 34 56"):
        return self.client.post(DELETE_URL, {"step": "phone", "phone": phone})

    def test_demande_verifiee_par_sms(self, deliver):
        self.assertContains(self.send(), "un code vient d’être envoyé par SMS")
        code = OTPCode.objects.get(phone="+22376123456", is_used=False).code
        response = self.client.post(DELETE_URL, {"step": "code", "code": code, "reason": "Je déménage"})
        self.assertContains(response, "Votre demande est enregistrée")
        request = AccountDeletionRequest.objects.get()
        self.assertEqual((request.user, request.source, request.reason), (self.user, "web", "Je déménage"))
        self.assertTrue(OTPCode.objects.get(code=code).is_used)

    def test_mauvais_code(self, deliver):
        self.send()
        response = self.client.post(DELETE_URL, {"step": "code", "code": "000000"})
        self.assertContains(response, "Code incorrect ou expiré")
        self.assertFalse(AccountDeletionRequest.objects.exists())

    def test_numero_inconnu_meme_reponse_sans_sms(self, deliver):
        self.assertContains(self.send("76 99 99 99"), "Si un compte OzkExpress existe")
        deliver.assert_not_called()

    def test_numero_invalide(self, deliver):
        self.assertContains(self.send("12"), "Numéro")
        deliver.assert_not_called()

    def test_trois_codes_par_heure_et_par_numero(self, deliver):
        for _ in range(3):
            self.send()
        self.assertContains(self.send(), "Trop de demandes de code")
        self.assertEqual(deliver.call_count, 3)


class DeleteAccountTests(TestCase):
    def test_suppression_efface_les_donnees_personnelles(self):
        courier = make_courier()
        courier.momo_provider, courier.momo_phone = "orange_money", "+22376000001"
        courier.save()
        add_doc(courier, doc_type="national_id")
        user = courier.user
        user.first_name, user.push_token = "Moussa", "token"
        user.save()
        AccountDeletionRequest.objects.create(user=user, phone=user.phone, source="web")
        delete_account(user)
        user.refresh_from_db()
        courier.refresh_from_db()
        self.assertFalse(user.is_active)
        self.assertTrue(user.phone.startswith("supprime-"))
        self.assertEqual((user.first_name, user.push_token, user.has_usable_password()), ("Compte", None, False))
        self.assertEqual((courier.momo_phone, courier.status, courier.documents.count()), ("", "suspended", 0))
        self.assertEqual(AccountDeletionRequest.objects.get().status, "done")
        # Le numéro est libéré : la personne peut recréer un compte
        User.objects.create_user(phone="+22371000001", user_type="client")

    def test_refusee_pendant_une_commande(self):
        client = User.objects.create_user(phone="+22370000910", user_type="client")
        delivery = make_delivery(client)
        self.assertEqual(delivery.status, RequestStatus.PENDING)
        with self.assertRaises(BusinessLogicError):
            delete_account(client)
        client.refresh_from_db()
        self.assertTrue(client.is_active)

    def test_action_du_back_office(self):
        admin = User.objects.create_superuser(phone="+22379999996", password="test-pass-123")
        self.client.force_login(admin)
        user = User.objects.create_user(phone="+22370000911", user_type="client")
        request = AccountDeletionRequest.objects.create(user=user, phone=user.phone, source="web")
        response = self.client.post(
            reverse("admin:accounts_accountdeletionrequest_changelist"),
            {"action": "delete_accounts", "_selected_action": [str(request.pk)]}, follow=True,
        )
        self.assertContains(response, "1 compte(s) supprimé(s).")
        request.refresh_from_db()
        self.assertEqual((request.status, request.processed_by), ("done", admin))
