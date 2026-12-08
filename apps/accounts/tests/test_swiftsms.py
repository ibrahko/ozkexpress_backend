"""
Envoi de l'OTP par l'API HTTP SwiftSMSPro et commande `swiftsms_check`, contre
une fausse API locale : les vraies requêtes HTTP partent et sont enregistrées.
`manage.py test apps.accounts.tests.test_swiftsms`
"""
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
from unittest import mock
from urllib.parse import parse_qs, urlparse

from django.core.management import CommandError, call_command
from django.test import TestCase

from apps.accounts.models import OTPCode
from apps.accounts.services import OTPService
from core import swiftsms

PHONE = "+22376123456"
API_KEY = "cle-secrete-123"
SEND = "/restsms/httppost"
BALANCE = "/restsms/client-info/balance"
SENDERS = "/restsms/client-info/sender-ids"
NO_TWILIO = dict(TWILIO_ACCOUNT_SID="", TWILIO_AUTH_TOKEN="", TWILIO_PHONE_NUMBER="")
TWILIO = dict(TWILIO_ACCOUNT_SID="AC-test", TWILIO_AUTH_TOKEN="t", TWILIO_PHONE_NUMBER="+15550001111")
UNAUTHORISED = (401, {"description": "Invalid API credentials", "error": "UN_AUTHORISED", "messages": None})


def sms_reply(status="MESSAGE_ACCEPTED", http_status=202):
    return http_status, {
        "description": "Message has been accepted",
        "messages": [{"message_id": "msg-42", "phone": PHONE, "total_sms": 1, "sms_status": status}],
        "error": None,
    }


class FakeApi(BaseHTTPRequestHandler):
    """Répond selon server.routes et enregistre chaque appel dans server.calls."""

    def log_message(self, *args):
        pass

    def reply(self):
        url = urlparse(self.path)
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else b""
        self.server.calls.append({"method": self.command, "path": url.path,
                                  "query": parse_qs(url.query), "json": json.loads(body) if body else None})
        status, payload = self.server.routes.get(url.path, (404, {"error": "NOT_FOUND"}))
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = reply


class FakeApiMixin:
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), FakeApi)
        self.server.daemon_threads = True
        self.server.calls = []
        self.server.routes = {SEND: sms_reply()}
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.config = dict(
            DEBUG=False, OTP_CHANNEL="swiftsms", OTP_ALLOW_SMS_FAILURE=False,
            SWIFTSMS_API_URL=f"http://127.0.0.1:{self.server.server_address[1]}",
            SWIFTSMS_API_USER="api-user", SWIFTSMS_API_KEY=API_KEY, SWIFTSMS_USER_ID="papusko",
            SWIFTSMS_SENDER_ID="OZK EXPRESS", SWIFTSMS_TIMEOUT=3, **NO_TWILIO,
        )

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def calls(self, method=None):
        return [c for c in self.server.calls if method in (None, c["method"])]


class SwiftSmsOtpTests(FakeApiMixin, TestCase):
    def test_otp_envoye_par_api_http(self):
        with self.settings(**self.config):
            self.assertTrue(OTPService.request_otp(PHONE))
        [call] = self.calls()
        self.assertEqual((call["method"], call["path"]), ("POST", SEND))
        sent = call["json"]
        self.assertEqual(
            {k: sent[k] for k in ("api_user", "api_key", "userid", "senderid", "phones")},
            {"api_user": "api-user", "api_key": API_KEY, "userid": "papusko",
             "senderid": "OZK EXPRESS", "phones": PHONE},
        )
        code = OTPCode.objects.get(phone=PHONE, is_used=False).code
        self.assertIn(code, sent["sms"])
        self.assertTrue(sent["sms"].isascii())

    def test_ni_code_ni_cle_dans_les_journaux(self):
        with self.settings(**self.config), self.assertLogs("core.swiftsms", "INFO") as logs:
            OTPService.request_otp(PHONE)
        output = "\n".join(logs.output)
        self.assertIn("message_id=msg-42", output)
        self.assertNotIn(API_KEY, output)
        self.assertNotIn(OTPCode.objects.get(phone=PHONE).code, output)

    def test_solde_insuffisant_sans_secours(self):
        self.server.routes[SEND] = sms_reply("NOT_CREDIT")
        with self.settings(**self.config), self.assertLogs("core.swiftsms", "ERROR") as logs:
            self.assertFalse(OTPService.request_otp(PHONE))
        self.assertIn("NOT_CREDIT : solde insuffisant", logs.output[0])
        self.assertNotIn(API_KEY, logs.output[0])

    def test_identifiants_refuses_bascule_sur_twilio(self):
        self.server.routes[SEND] = UNAUTHORISED
        with self.settings(**{**self.config, **TWILIO}), \
             mock.patch.object(OTPService, "send_sms", return_value=True) as twilio_sms:
            self.assertTrue(OTPService.request_otp(PHONE))
        twilio_sms.assert_called_once()

    def test_api_injoignable(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            closed_port = probe.getsockname()[1]
        config = {**self.config, "SWIFTSMS_API_URL": f"http://127.0.0.1:{closed_port}"}
        with self.settings(**config), self.assertLogs("core.swiftsms", "ERROR") as logs:
            self.assertIsNone(swiftsms.send_sms(PHONE, "Test"))
        self.assertIn("API injoignable (ConnectionError)", logs.output[0])

    def test_reponse_illisible(self):
        self.server.routes[SEND] = (500, b"<html>Erreur</html>")
        with self.settings(**self.config), self.assertLogs("core.swiftsms", "ERROR") as logs:
            self.assertIsNone(swiftsms.send_sms(PHONE, "Test"))
        self.assertIn("réponse illisible (HTTP 500)", logs.output[0])

    def test_non_configure_ignore(self):
        with self.settings(**{**self.config, "SWIFTSMS_API_KEY": ""}), \
             mock.patch("core.swiftsms.send_sms") as send:
            self.assertFalse(OTPService.request_otp(PHONE))
        send.assert_not_called()


class SwiftSmsCheckCommandTests(FakeApiMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.server.routes.update({
            BALANCE: (200, {"userId": "papusko", "currency": "XOF", "balance": 1000.0,
                            "formattedBalance": "1,000.00"}),
            SENDERS: (200, {"total": 1, "approved": 1,
                            "senderIds": [{"senderId": "OZK EXPRESS", "status": "APPROVED"}]}),
        })

    def run_check(self, *args, **config):
        out = StringIO()
        with self.settings(**{**self.config, **config}):
            call_command("swiftsms_check", *args, stdout=out)
        return out.getvalue()

    def test_compte_pret_sans_envoyer_de_sms(self):
        output = self.run_check()
        self.assertIn("Solde : 1,000.00 XOF", output)
        self.assertIn("« OZK EXPRESS » : APPROVED", output)
        self.assertNotIn(API_KEY, output)
        self.assertEqual(self.calls("POST"), [])
        balance = next(c for c in self.calls() if c["path"] == BALANCE)
        self.assertEqual(balance["query"]["userid"], ["papusko"])

    def test_solde_vide_et_expediteur_different(self):
        self.server.routes[BALANCE] = (200, {"currency": "XOF", "balance": 0})
        self.server.routes[SENDERS] = (200, {"senderIds": [{"senderId": "OZKEXPRESS", "status": "APPROVED"}]})
        output = self.run_check()
        self.assertIn("aucun SMS ne partira avant une recharge", output)
        self.assertIn("« OZK EXPRESS » introuvable sur le compte (trouvés : « OZKEXPRESS »)", output)

    def test_identifiants_refuses(self):
        self.server.routes[BALANCE] = UNAUTHORISED
        with self.assertRaisesMessage(CommandError, "UN_AUTHORISED : identifiants API refusés"):
            self.run_check()

    def test_variables_manquantes(self):
        with self.assertRaisesMessage(CommandError, "Variables manquantes : SWIFTSMS_API_KEY, SWIFTSMS_USER_ID."):
            self.run_check(SWIFTSMS_API_KEY="", SWIFTSMS_USER_ID="")

    def test_sms_de_test(self):
        output = self.run_check("--send", "76 12 34 56")
        [sent] = self.calls("POST")
        self.assertEqual(sent["json"]["phones"], PHONE)
        self.assertIn("SMS de test pris en charge pour +22376123456 (message_id=msg-42)", output)

    def test_sms_de_test_refuse(self):
        self.server.routes[SEND] = sms_reply("UNKNOWN_HEADER")
        with self.assertRaisesMessage(CommandError, "SMS de test vers +22376123456 refusé"), \
             self.assertLogs("core.swiftsms", "ERROR"):
            self.run_check("--send", "76123456")
