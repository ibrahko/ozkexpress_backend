"""
Mise en production : réglages Railway, contrôle de santé, notifications push
par Expo, alerte des coursiers proches, demande de suppression depuis l'app.
`manage.py test core.tests_production`
"""
import json
import os
import subprocess
import sys
from unittest import mock

from django.conf import settings
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import AccountDeletionRequest, User
from apps.notifications.push import send_push
from apps.notifications.services import NotificationService
from apps.services.tests.test_status_transitions import PICKUP, make_courier, make_delivery

TOKEN = "ExponentPushToken[abc123]"
SETTINGS_PROBE = (
    "import json, django; django.setup(); from django.conf import settings as s;"
    "print(json.dumps({'hosts': s.ALLOWED_HOSTS, 'cors_all': s.CORS_ALLOW_ALL_ORIGINS,"
    "'ssl': s.SECURE_SSL_REDIRECT, 'exempt': s.SECURE_REDIRECT_EXEMPT, 'debug': s.DEBUG,"
    "'rates': s.REST_FRAMEWORK['DEFAULT_THROTTLE_RATES'],"
    "'classes': s.REST_FRAMEWORK['DEFAULT_THROTTLE_CLASSES'], 'storage': s.STATICFILES_STORAGE}))"
)


def load_railway_settings(**env):
    """Charge config.settings.railway dans un processus à part, avec ces variables."""
    base = {k: v for k, v in os.environ.items() if not k.startswith(("DJANGO_", "REDIS_URL", "DATABASE_URL"))}
    full = {**base, "DJANGO_SETTINGS_MODULE": "config.settings.railway", **env}
    return subprocess.run([sys.executable, "-c", SETTINGS_PROBE], env=full, cwd=settings.BASE_DIR,
                          capture_output=True, text=True, timeout=60)


class RailwaySettingsTests(TestCase):
    SECRET = "s" * 50
    REDIS = "redis://localhost:6379/1"

    def test_reglages_de_production(self):
        result = load_railway_settings(DJANGO_SECRET_KEY=self.SECRET, REDIS_URL=self.REDIS,
                                       DJANGO_ALLOWED_HOSTS="loving-analysis-production-bff2.up.railway.app")
        self.assertEqual(result.returncode, 0, result.stderr[-800:])
        loaded = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertIn("healthcheck.railway.app", loaded["hosts"])
        self.assertFalse(loaded["debug"])
        self.assertFalse(loaded["cors_all"])
        self.assertTrue(loaded["ssl"])
        self.assertEqual(loaded["exempt"], [r"^health/$"])
        self.assertEqual(len(loaded["classes"]), 2)  # limites globales actives
        missing = set(settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]) - set(loaded["rates"])
        self.assertEqual(missing, set())  # document_upload compris
        self.assertEqual(loaded["rates"]["otp_request_hour"], "100/hour")
        self.assertIn("CompressedManifest", loaded["storage"])

    def test_refuse_de_demarrer_sans_cle(self):
        result = load_railway_settings(REDIS_URL=self.REDIS)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_SECRET_KEY", result.stderr)

    def test_refuse_de_demarrer_sans_redis(self):
        result = load_railway_settings(DJANGO_SECRET_KEY=self.SECRET, REDIS_URL="redis://127.0.0.1:1/0")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Redis injoignable", result.stderr)

    def test_construction_de_l_image_sans_cle_ni_redis(self):
        result = load_railway_settings(DJANGO_BUILD_STEP="1")
        self.assertEqual(result.returncode, 0, result.stderr[-800:])


class HealthCheckTests(TestCase):
    def test_base_et_cache_verifies(self):
        response = self.client.get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok", "service": "OzkExpress API",
                                           "database": "ok", "cache": "ok", "photos": "non configuré"})

    def test_cache_en_panne_503(self):
        with mock.patch("core.health.cache.set", side_effect=ConnectionError), \
             self.assertLogs("core.health", "ERROR"):
            response = self.client.get("/health/")
        self.assertEqual((response.status_code, response.json()["cache"]), (503, "erreur"))


def expo_reply(*tickets):
    return mock.Mock(json=mock.Mock(return_value={"data": list(tickets)}))


@mock.patch("apps.notifications.push.requests.post")
class ExpoPushTests(TestCase):
    def test_envoi_par_lots_de_100(self, post):
        post.side_effect = lambda url, json, **kw: expo_reply(*[{"status": "ok"}] * len(json))
        messages = [{"to": TOKEN, "title": "t", "body": "b"}] * 250
        self.assertEqual(send_push(messages), 250)
        self.assertEqual([len(call.kwargs["json"]) for call in post.call_args_list], [100, 100, 50])

    def test_jeton_invalide_efface(self, post):
        user = User.objects.create_user(phone="+22370000801", user_type="client", push_token=TOKEN)
        post.return_value = expo_reply({"status": "error", "details": {"error": "DeviceNotRegistered"}})
        send_push([{"to": TOKEN, "title": "t", "body": "b"}])
        user.refresh_from_db()
        self.assertIsNone(user.push_token)

    def test_notification_envoyee_apres_validation(self, post):
        post.return_value = expo_reply({"status": "ok"})
        user = User.objects.create_user(phone="+22370000802", user_type="client", push_token=TOKEN)
        with self.captureOnCommitCallbacks(execute=True):
            NotificationService.send(user, "service_accepted", "Commande acceptée", "En route", {"id": 5})
        sent = post.call_args.kwargs["json"][0]
        self.assertEqual((sent["to"], sent["title"], sent["data"]), (TOKEN, "Commande acceptée", {"id": 5}))

    def test_jeton_non_expo_ignore(self, post):
        user = User.objects.create_user(phone="+22370000803", user_type="client", push_token="fcm-ancien")
        with self.captureOnCommitCallbacks(execute=True):
            NotificationService.send(user, "service_accepted", "t", "b")
        post.assert_not_called()


@mock.patch("apps.notifications.push.requests.post")
class NearbyAlertTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(phone="+22370000810", user_type="client")

    def online_courier(self, phone, plate, location=PICKUP, token=TOKEN):
        courier = make_courier(phone=phone, plate=plate)
        courier.user.push_token = token
        courier.user.save()
        courier.go_online()
        courier.last_known_location, courier.last_location_update = location, timezone.now()
        courier.save()
        return courier

    def alerted(self, post, **delivery):
        post.side_effect = lambda url, json, **kw: expo_reply(*[{"status": "ok"}] * len(json))
        with self.captureOnCommitCallbacks(execute=True):
            make_delivery(self.client_user, **delivery)
        return [m["to"] for call in post.call_args_list for m in call.kwargs["json"]]

    def test_coursiers_proches_alertes(self, post):
        from django.contrib.gis.geos import Point
        self.online_courier("+22371000101", "AA-0001-MD", token="ExponentPushToken[proche]")
        self.online_courier("+22371000102", "AA-0002-MD", location=Point(-7.70, 12.90, srid=4326),
                            token="ExponentPushToken[loin]")
        offline = make_courier(phone="+22371000103", plate="AA-0003-MD")
        offline.user.push_token = "ExponentPushToken[horsligne]"
        offline.user.save()
        self.assertEqual(self.alerted(post), ["ExponentPushToken[proche]"])
        sent = post.call_args.kwargs["json"][0]
        self.assertEqual((sent["channelId"], sent["data"]["screen"]), ("requests", "IncomingRequest"))

    def test_mobile_money_seulement_coursiers_verifies(self, post):
        self.online_courier("+22371000104", "AA-0004-MD")
        self.assertEqual(self.alerted(post, payment_method="momo_courier"), [])


class AppDeletionRequestTests(TestCase):
    def test_demande_depuis_l_app(self):
        user = User.objects.create_user(phone="+22370000820", user_type="client")
        api = APIClient()
        self.assertEqual(api.post("/api/v1/auth/me/deletion-request/").status_code, 401)
        api.force_authenticate(user)
        self.assertIsNone(api.get("/api/v1/auth/me/deletion-request/").data["status"])
        response = api.post("/api/v1/auth/me/deletion-request/", {"reason": "Plus besoin"}, format="json")
        self.assertEqual((response.status_code, response.data["status"]), (201, "pending"))
        deletion = AccountDeletionRequest.objects.get()
        self.assertEqual((deletion.source, deletion.reason), ("app", "Plus besoin"))
        api.post("/api/v1/auth/me/deletion-request/", {}, format="json")
        self.assertEqual(AccountDeletionRequest.objects.count(), 1)
