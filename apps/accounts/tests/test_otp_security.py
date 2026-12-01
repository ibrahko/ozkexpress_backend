"""
Code OTP : jamais dans les logs en production, tiré au hasard cryptographique,
5 essais maximum, numéros maliens normalisés, envois limités par numéro.
`manage.py test apps.accounts.tests.test_otp_security`
"""
import importlib
from unittest import mock

from django.apps import apps as django_apps
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.tests.throttling import production_rates

from apps.accounts.models import OTPCode, User
from apps.accounts.services import OTPService

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
PHONE = "+22376123456"
TWILIO = dict(
    TWILIO_ACCOUNT_SID="AC-test", TWILIO_AUTH_TOKEN="token", TWILIO_PHONE_NUMBER="+15550001111",
    TWILIO_WHATSAPP_NUMBER="", TWILIO_WHATSAPP_CONTENT_SID="", OTP_ALLOW_SMS_FAILURE=False,
)


def logged_text(log_mock):
    return " ".join(str(call) for call in log_mock.mock_calls)


@override_settings(DEBUG=False, **TWILIO)
class OtpNeverLoggedTests(TestCase):
    def request(self, sent=True):
        with mock.patch.object(OTPService, "send_sms", return_value=sent), \
             mock.patch("apps.accounts.services.logger") as log:
            ok = OTPService.request_otp(PHONE)
        return ok, OTPCode.objects.get(phone=PHONE, is_used=False).code, log

    def test_code_absent_des_logs_en_production(self):
        ok, code, log = self.request(sent=True)
        self.assertTrue(ok)
        self.assertNotIn(code, logged_text(log))

    def test_envoi_rate_refuse_et_code_absent_des_logs(self):
        ok, code, log = self.request(sent=False)
        self.assertFalse(ok)
        self.assertNotIn(code, logged_text(log))

    @override_settings(OTP_ALLOW_SMS_FAILURE=True)
    def test_mode_test_explicite_accepte_l_echec(self):
        ok, code, log = self.request(sent=False)
        self.assertTrue(ok)
        self.assertIn(code, logged_text(log))  # seul cas voulu, activé à la main

    @override_settings(TWILIO_ACCOUNT_SID="", TWILIO_AUTH_TOKEN="")
    def test_sans_twilio_en_production_l_envoi_echoue(self):
        self.assertFalse(OTPService.request_otp(PHONE))

    @override_settings(DEBUG=True, TWILIO_ACCOUNT_SID="", TWILIO_AUTH_TOKEN="")
    def test_en_debug_le_code_est_lisible_en_console(self):
        with mock.patch("apps.accounts.services.logger") as log:
            self.assertTrue(OTPService.request_otp(PHONE))
        code = OTPCode.objects.get(phone=PHONE, is_used=False).code
        self.assertIn(code, logged_text(log))


class OtpCodeTests(TestCase):
    def test_code_tire_par_secrets(self):
        with mock.patch("apps.accounts.services.secrets.randbelow", return_value=0) as rnd:
            self.assertEqual(OTPService.generate_code(), "100000")
        rnd.assert_called_once_with(900000)

    def test_cinq_mauvais_codes_invalident_le_code(self):
        otp = OTPService.create_otp(PHONE)
        wrong = "000000" if otp.code != "000000" else "999999"
        for _ in range(OTPService.MAX_ATTEMPTS):
            self.assertIsNone(OTPService.find_valid(PHONE, wrong))
        self.assertIsNone(OTPService.find_valid(PHONE, otp.code))  # même le bon code
        otp.refresh_from_db()
        self.assertTrue(otp.is_used)

    def test_bon_code_avant_la_limite(self):
        otp = OTPService.create_otp(PHONE)
        wrong = "000000" if otp.code != "000000" else "999999"
        for _ in range(OTPService.MAX_ATTEMPTS - 1):
            OTPService.find_valid(PHONE, wrong)
        self.assertEqual(OTPService.find_valid(PHONE, otp.code), otp)


@production_rates()
@override_settings(CACHES=LOCMEM_CACHE, DEBUG=True, TWILIO_ACCOUNT_SID="", TWILIO_AUTH_TOKEN="")
class OtpApiTests(TestCase):
    def setUp(self):
        cache.clear()
        self.api = APIClient()

    def request_otp(self, phone, ip="10.0.2.1"):
        return self.api.post("/api/v1/auth/otp/request/", {"phone": phone}, format="json", REMOTE_ADDR=ip)

    def verify(self, phone, code, user_type="client"):
        data = {"phone": phone, "code": code, "user_type": user_type}
        return self.api.post("/api/v1/auth/otp/verify/", data, format="json")

    def test_formats_locaux_et_internationaux_donnent_le_meme_compte(self):
        self.assertEqual(self.request_otp("76 12 34 56").status_code, 200)
        code = OTPCode.objects.get(phone=PHONE, is_used=False).code
        self.assertEqual(self.verify("+223 76 12 34 56", code).status_code, 200)
        self.assertEqual(list(User.objects.values_list("phone", flat=True)), [PHONE])

    def test_numero_etranger_refuse(self):
        self.assertEqual(self.request_otp("+33612345678").status_code, 400)
        self.assertFalse(OTPCode.objects.exists())

    def test_inscription_admin_impossible(self):
        self.request_otp(PHONE)
        code = OTPCode.objects.get(phone=PHONE, is_used=False).code
        self.assertEqual(self.verify(PHONE, code, user_type="admin").status_code, 400)
        self.assertFalse(User.objects.exists())

    def test_envois_limites_par_numero_meme_depuis_plusieurs_ip(self):
        codes = [self.request_otp(PHONE, ip=f"10.0.3.{i}").status_code for i in range(6)]
        self.assertEqual(codes[:5], [200] * 5)
        self.assertEqual(codes[5], 429)


class NormalizePhonesMigrationTests(TestCase):
    def test_numeros_locaux_normalises_sans_ecraser_un_autre_compte(self):
        migration = importlib.import_module("apps.accounts.migrations.0004_normalize_user_phones")
        local = User.objects.create(phone="76123450")
        taken = User.objects.create(phone="76123451")
        User.objects.create(phone="+22376123451")  # forme normalisée déjà prise
        invalid = User.objects.create(phone="12345")

        migration.normalize_user_phones(django_apps, None)

        for user, expected in ((local, "+22376123450"), (taken, "76123451"), (invalid, "12345")):
            user.refresh_from_db()
            self.assertEqual(user.phone, expected)


@override_settings(OTP_CHANNEL="console", **TWILIO)
class OtpConsoleChannelTests(TestCase):
    """OTP_CHANNEL=console : aucun SMS, même avec Twilio configuré dans le .env."""

    def test_aucun_envoi_et_code_affiche_en_developpement(self):
        with override_settings(DEBUG=True), \
             mock.patch.object(OTPService, "send_sms") as sms, \
             mock.patch("apps.accounts.services.logger") as log:
            self.assertTrue(OTPService.request_otp(PHONE))
        sms.assert_not_called()
        self.assertIn(OTPCode.objects.get(phone=PHONE).code, logged_text(log))

    def test_refuse_hors_developpement(self):
        with override_settings(DEBUG=False), mock.patch.object(OTPService, "send_sms") as sms:
            self.assertFalse(OTPService.request_otp(PHONE))
        sms.assert_not_called()
