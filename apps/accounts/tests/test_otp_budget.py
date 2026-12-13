"""
Protection du crédit SMS : plafond global de codes par heure, limite horaire
par adresse IP, même refus sur la page web de suppression de compte.
`manage.py test apps.accounts.tests.test_otp_budget`
"""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient
from rest_framework.throttling import SimpleRateThrottle

from apps.accounts.models import OTPCode, User
from apps.accounts.tests.throttling import production_rates

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
NO_TWILIO = dict(DEBUG=True, TWILIO_ACCOUNT_SID="", TWILIO_AUTH_TOKEN="")


class OtpApiCase(TestCase):
    def setUp(self):
        cache.clear()
        self.api = APIClient()

    def request_otp(self, n, ip):
        phone = f"+2237612{n:04d}"
        return self.api.post("/api/v1/auth/otp/request/", {"phone": phone}, format="json", REMOTE_ADDR=ip)


@production_rates()
@override_settings(CACHES=LOCMEM_CACHE, OTP_GLOBAL_HOURLY_LIMIT=2, **NO_TWILIO)
class GlobalOtpCapTests(OtpApiCase):
    def test_plafond_global_bloque_meme_depuis_plusieurs_ip(self):
        answers = [self.request_otp(n, ip=f"10.0.9.{n}") for n in range(3)]
        self.assertEqual([a.status_code for a in answers], [200, 200, 429])
        self.assertIn("Trop de demandes de code", answers[2].json()["detail"])
        self.assertEqual(OTPCode.objects.count(), 2)  # aucun code créé au-delà

    def test_une_seule_alerte_par_heure(self):
        with mock.patch("core.sms_budget.logger") as log:
            for n in range(5):
                self.request_otp(n, ip=f"10.0.9.{n}")
        self.assertEqual(log.error.call_count, 1)

    def test_page_web_de_suppression_refuse_aussi(self):
        User.objects.create_user(phone="+22376129999", user_type="client")
        for n in range(2):
            self.request_otp(n, ip=f"10.0.9.{n}")
        page = self.client.post("/supprimer-mon-compte/", {"phone": "76129999"})
        self.assertContains(page, "Trop de demandes de code")


@override_settings(CACHES=LOCMEM_CACHE, **NO_TWILIO)
class HourlyIpLimitTests(OtpApiCase):
    RATES = {"otp_request": "1000/minute", "otp_request_hour": "3/hour", "otp_request_phone": "1000/hour"}

    def test_limite_horaire_par_adresse_ip(self):
        with mock.patch.dict(SimpleRateThrottle.THROTTLE_RATES, self.RATES):
            codes = [self.request_otp(n, ip="10.0.8.1").status_code for n in range(4)]
            other_ip = self.request_otp(9, ip="10.0.8.2").status_code
        self.assertEqual(codes, [200, 200, 200, 429])
        self.assertEqual(other_ip, 200)
