"""
Prise de compte : inscription sans preuve du numéro, mot de passe = numéro,
connexion sans limite d'essais.
`manage.py test apps.accounts.tests.test_account_security`
"""
import importlib

from django.apps import apps as django_apps
from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.tests.throttling import production_rates

from apps.accounts.models import User
from apps.accounts.services import AuthService, OTPService
from apps.workforce.models import WorkerStatus

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
VICTIM = "+22376000001"


def wrong_code(otp):
    return "111111" if otp.code != "111111" else "222222"


def courier_payload(phone=VICTIM, code=None, plate="AB-1000-MD"):
    payload = {
        "phone": phone, "first_name": "Moussa", "last_name": "Traoré",
        "vehicle": {
            "vehicle_type": "moto", "vehicle_brand": "Yamaha", "vehicle_model": "YBR 125",
            "vehicle_plate": plate, "chassis_number": f"CH-{plate}", "license_number": f"LIC-{plate}",
        },
    }
    if code is not None:
        payload["code"] = code
    return payload


def login(api, phone, password, ip="10.0.0.1"):
    return api.post("/api/v1/auth/login/", {"phone": phone, "password": password},
                    format="json", REMOTE_ADDR=ip)


@override_settings(CACHES=LOCMEM_CACHE)
class RegistrationRequiresOtpTests(TestCase):
    def setUp(self):
        cache.clear()
        self.api = APIClient()

    def register(self, payload, kind="courier"):
        return self.api.post(f"/api/v1/auth/register/{kind}/", payload, format="json")

    def test_inscription_sans_code_refusee(self):
        self.assertEqual(self.register(courier_payload()).status_code, 400)
        self.assertFalse(User.objects.filter(phone=VICTIM).exists())

    def test_inscription_avec_mauvais_code_refusee(self):
        otp = OTPService.create_otp(VICTIM)
        self.assertEqual(self.register(courier_payload(code=wrong_code(otp))).status_code, 400)
        self.assertFalse(User.objects.filter(phone=VICTIM).exists())

    def test_inscription_avec_code_valide(self):
        otp = OTPService.create_otp(VICTIM)
        self.assertEqual(self.register(courier_payload(code=otp.code)).status_code, 201)
        user = User.objects.get(phone=VICTIM)
        self.assertTrue(user.is_phone_verified)
        self.assertFalse(user.has_usable_password())
        self.assertFalse(user.check_password(VICTIM))
        self.assertEqual(user.courier_profile.status, WorkerStatus.PENDING)
        otp.refresh_from_db()
        self.assertTrue(otp.is_used)

    def test_inscription_chauffeur_avec_code_valide(self):
        otp = OTPService.create_otp(VICTIM)
        payload = courier_payload(code=otp.code)
        self.assertEqual(self.register(payload, kind="driver").status_code, 201)
        self.assertFalse(User.objects.get(phone=VICTIM).has_usable_password())

    def test_un_code_ne_sert_qu_une_fois(self):
        otp = OTPService.create_otp(VICTIM)
        self.assertTrue(otp.consume())
        self.assertFalse(otp.consume())

    def test_scenario_de_prise_de_compte_bloque(self):
        # L'attaquant tente d'inscrire le numéro de la victime : refusé sans code
        self.assertEqual(self.register(courier_payload()).status_code, 400)
        # La victime s'inscrit normalement par OTP
        AuthService.get_or_create_user(VICTIM, "client")
        # L'ancien mot de passe « = numéro » ne marche pas
        self.assertEqual(login(self.api, VICTIM, VICTIM).status_code, 400)


@production_rates()
@override_settings(CACHES=LOCMEM_CACHE)
class PasswordLoginTests(TestCase):
    def setUp(self):
        cache.clear()
        self.api = APIClient()
        self.user, _ = AuthService.get_or_create_user(VICTIM, "courier")

    def test_aucun_mot_de_passe_par_defaut(self):
        self.assertFalse(self.user.has_usable_password())
        self.assertEqual(login(self.api, VICTIM, VICTIM).status_code, 400)

    def test_choisir_puis_changer_son_mot_de_passe(self):
        self.api.force_authenticate(self.user)
        url = "/api/v1/auth/change-password/"
        first = {"new_password": "Kalaban-2026", "confirm_password": "Kalaban-2026"}
        self.assertEqual(self.api.post(url, first, format="json").status_code, 200)
        # Ensuite, le mot de passe actuel est exigé
        second = {"new_password": "Badalabougou-7", "confirm_password": "Badalabougou-7"}
        self.assertEqual(self.api.post(url, second, format="json").status_code, 400)
        second["current_password"] = "Kalaban-2026"
        self.assertEqual(self.api.post(url, second, format="json").status_code, 200)
        self.api.force_authenticate(None)
        self.assertEqual(login(self.api, VICTIM, "Badalabougou-7").status_code, 200)

    def test_connexion_limitee_par_adresse_ip(self):
        codes = [login(self.api, VICTIM, f"essai-{i}").status_code for i in range(6)]
        self.assertEqual(codes[:5], [400] * 5)
        self.assertEqual(codes[5], 429)

    def test_connexion_limitee_par_numero_meme_depuis_plusieurs_ip(self):
        codes = [login(self.api, VICTIM, f"essai-{i}", ip=f"10.0.1.{i}").status_code for i in range(11)]
        self.assertEqual(codes[:10], [400] * 10)
        self.assertEqual(codes[10], 429)


class ResetPhonePasswordsMigrationTests(TestCase):
    def test_mots_de_passe_numero_et_vides_neutralises(self):
        migration = importlib.import_module("apps.accounts.migrations.0002_reset_phone_passwords")
        phone_pwd = User.objects.create_user(phone="+22376000010", password="+22376000010")
        empty_pwd = User.objects.create(phone="+22376000011")
        own_pwd = User.objects.create_user(phone="+22376000012", password="Sotuba-2026")

        migration.reset_phone_passwords(django_apps, None)

        for user in (phone_pwd, empty_pwd):
            user.refresh_from_db()
            self.assertFalse(user.has_usable_password())
        own_pwd.refresh_from_db()
        self.assertTrue(own_pwd.check_password("Sotuba-2026"))
