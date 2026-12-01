"""
Messages d'erreur affichés tels quels par l'app : une phrase lisible,
jamais la représentation Python des erreurs de validation.
"""
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.services import OTPService
from core.exceptions import readable_message

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


class ReadableMessageTests(TestCase):
    def test_premier_message_du_premier_champ(self):
        detail = {"code": ["Code OTP invalide ou expiré."], "phone": ["Autre."]}
        self.assertEqual(readable_message(detail), "Code OTP invalide ou expiré.")

    def test_liste_et_texte(self):
        self.assertEqual(readable_message(["Refusé."]), "Refusé.")
        self.assertEqual(readable_message("Non trouvé."), "Non trouvé.")
        self.assertEqual(readable_message({}), "")


@override_settings(CACHES=LOCMEM_CACHE)
class AuthErrorMessageTests(TestCase):
    def setUp(self):
        cache.clear()
        self.api = APIClient()

    def test_mauvais_code_otp(self):
        OTPService.create_otp("+22370123456")
        res = self.api.post("/api/v1/auth/otp/verify/",
                            {"phone": "70123456", "code": "000000", "user_type": "client"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertEqual(res.json()["error"]["message"], "Code OTP invalide ou expiré.")
        self.assertIn("code", res.json()["error"]["fields"])  # détail par champ conservé

    def test_numero_invalide(self):
        res = self.api.post("/api/v1/auth/otp/request/", {"phone": "123"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertTrue(res.json()["error"]["message"].startswith("Numéro de téléphone invalide"))
