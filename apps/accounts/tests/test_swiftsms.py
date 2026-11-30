"""
Envoi de l'OTP par SwiftSMSPro (SMPP), contre une fausse passerelle SMPP locale :
le protocole est réellement échangé (bind_transceiver, submit_sm, unbind).
`manage.py test apps.accounts.tests.test_swiftsms`
"""
import socket
import socketserver
import struct
import threading
from unittest import mock

from django.test import TestCase

from apps.accounts.models import OTPCode
from apps.accounts.services import OTPService
from core import smpp

PHONE = "+22376123456"
BIND, SUBMIT, UNBIND, ENQUIRE = 0x09, 0x04, 0x06, 0x15
NO_TWILIO = dict(TWILIO_ACCOUNT_SID="", TWILIO_AUTH_TOKEN="", TWILIO_PHONE_NUMBER="")


def recv_exact(sock, size):
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            return b""
        data += chunk
    return data


class FakeSmsc(socketserver.BaseRequestHandler):
    """Passerelle minimale : répond aux PDU et les enregistre."""

    def reply(self, command, sequence, body=b"", status=0):
        self.request.sendall(struct.pack(">IIII", 16 + len(body), command | 0x80000000, status, sequence) + body)

    def handle(self):
        while True:
            header = recv_exact(self.request, 16)
            if not header:
                return
            length, command, _status, sequence = struct.unpack(">IIII", header)
            body = recv_exact(self.request, length - 16)
            self.server.received.append((command, body))
            if command == BIND:
                status = self.server.bind_status
                self.reply(BIND, sequence, b"" if status else b"FAKESMSC\x00", status)
            elif command == SUBMIT:
                self.reply(SUBMIT, sequence, b"msg-42\x00")
            elif command in (UNBIND, ENQUIRE):
                self.reply(command, sequence)
                if command == UNBIND:
                    return


class SwiftSmsOtpTests(TestCase):
    def setUp(self):
        self.server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), FakeSmsc)
        self.server.daemon_threads = True
        self.server.received, self.server.bind_status = [], 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.config = dict(
            DEBUG=False, OTP_CHANNEL="swiftsms", OTP_ALLOW_SMS_FAILURE=False,
            SWIFTSMS_SMPP_HOST="127.0.0.1", SWIFTSMS_SMPP_PORT=self.server.server_address[1],
            SWIFTSMS_SYSTEM_ID="ozk-system", SWIFTSMS_PASSWORD="s3cret",
            SWIFTSMS_SENDER_ID="OzkExpress", SWIFTSMS_SMPP_TIMEOUT=3, **NO_TWILIO,
        )

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def commands(self):
        return [command for command, _ in self.server.received]

    def submitted(self):
        return next(body for command, body in self.server.received if command == SUBMIT)

    def test_otp_envoye_par_smpp(self):
        with self.settings(**self.config):
            self.assertTrue(OTPService.request_otp(PHONE))
        self.assertEqual(self.commands(), [BIND, SUBMIT, UNBIND])
        bind = self.server.received[0][1]
        self.assertTrue(bind.startswith(b"ozk-system\x00s3cret\x00"))
        body = self.submitted()
        # expéditeur alphanumérique (TON 5) → destinataire international sans « + » (TON 1, NPI 1)
        self.assertIn(b"\x05\x00OzkExpress\x00\x01\x01" + b"22376123456\x00", body)
        self.assertIn(OTPCode.objects.get(phone=PHONE, is_used=False).code.encode(), body)

    def test_expediteur_numerique(self):
        with self.settings(**{**self.config, "SWIFTSMS_SENDER_ID": "+22370000000"}):
            self.assertEqual(smpp.send_sms(PHONE, "Test"), "msg-42")
        self.assertIn(b"\x01\x0122370000000\x00\x01\x0122376123456\x00", self.submitted())

    def test_bind_refuse_sans_secours_echec(self):
        self.server.bind_status = 0x0D  # ESME_RBINDFAIL
        with self.settings(**self.config):
            self.assertFalse(OTPService.request_otp(PHONE))
        self.assertNotIn(SUBMIT, self.commands())

    def test_bind_refuse_bascule_sur_twilio(self):
        self.server.bind_status = 0x0D
        twilio = dict(TWILIO_ACCOUNT_SID="AC-test", TWILIO_AUTH_TOKEN="t", TWILIO_PHONE_NUMBER="+15550001111")
        with self.settings(**{**self.config, **twilio}), \
             mock.patch.object(OTPService, "send_sms", return_value=True) as twilio_sms:
            self.assertTrue(OTPService.request_otp(PHONE))
        twilio_sms.assert_called_once()

    def test_passerelle_injoignable(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            closed_port = probe.getsockname()[1]
        with self.settings(**{**self.config, "SWIFTSMS_SMPP_PORT": closed_port}):
            self.assertIsNone(smpp.send_sms(PHONE, "Test"))

    def test_non_configure_ignore(self):
        with self.settings(**{**self.config, "SWIFTSMS_SMPP_HOST": ""}), \
             mock.patch("core.smpp.send_sms") as smpp_send:
            self.assertFalse(OTPService.request_otp(PHONE))
        smpp_send.assert_not_called()
