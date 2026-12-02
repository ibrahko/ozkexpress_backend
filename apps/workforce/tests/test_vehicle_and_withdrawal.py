"""Étape 2 : infos véhicule du coursier et demande de retrait depuis l'app."""
from decimal import Decimal

from django.test import TestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.payments.models import Wallet, WithdrawalRequest
from apps.services.tests.test_status_transitions import make_courier
from apps.workforce.models import WorkerStatus


class VehicleInfoTests(TestCase):
    def setUp(self):
        self.api = APIClient()

    def patch_me(self, courier, **data):
        self.api.force_authenticate(courier.user)
        return self.api.patch("/api/v1/couriers/me/", data, format="json")

    def test_modifiable_tant_que_le_compte_est_en_attente(self):
        courier = make_courier("+22371960001", "VH-0001-MD", approved=False)
        res = self.patch_me(courier, vehicle_brand="Yamaha", vehicle_model="YBR 125", vehicle_plate=" ab-1234-md ")
        self.assertEqual(res.status_code, 200, res.data)
        self.assertEqual((res.data["vehicle_brand"], res.data["vehicle_plate"]), ("Yamaha", "AB-1234-MD"))

    def test_verrouille_une_fois_valide(self):
        courier = make_courier("+22371960002", "VH-0002-MD")
        self.assertNotEqual(courier.status, WorkerStatus.PENDING)
        self.assertEqual(self.patch_me(courier, vehicle_plate="ZZ-9999-MD").status_code, 400)
        self.assertEqual(self.patch_me(courier, license_number="ML-NEW").status_code, 400)
        # Marque, modèle, couleur restent modifiables
        self.assertEqual(self.patch_me(courier, vehicle_color="Bleu", vehicle_brand="Honda").status_code, 200)


class WithdrawalTests(TestCase):
    def setUp(self):
        self.courier = make_courier("+22371960003", "VH-0003-MD")
        self.wallet, _ = Wallet.objects.get_or_create(user=self.courier.user)
        Wallet.objects.filter(pk=self.wallet.pk).update(balance=Decimal("10000"))
        self.api = APIClient()
        # Utilisateur relu : son portefeuille en cache date d'avant le crédit
        self.api.force_authenticate(User.objects.get(pk=self.courier.user_id))

    def ask(self, amount, provider="orange_money", phone="75358632"):
        return self.api.post("/api/v1/payments/withdrawals/",
                             {"amount": amount, "provider": provider, "phone_number": phone}, format="json")

    def test_demande_enregistree_avec_numero_normalise(self):
        res = self.ask(6000)
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(WithdrawalRequest.objects.get().phone_number, "+22375358632")

    def test_retraits_en_attente_deduits_du_disponible(self):
        self.assertEqual(self.ask(6000).status_code, 201)
        res = self.ask(6000)
        self.assertEqual(res.status_code, 400)
        self.assertIn("4000", res.json()["error"]["message"])

    def test_seulement_orange_money_ou_wave(self):
        self.assertEqual(self.ask(1000, provider="stripe").status_code, 400)
        self.assertEqual(self.ask(1000, provider="cash").status_code, 400)
