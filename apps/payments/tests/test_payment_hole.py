"""
Trou financier des paiements mobiles : choisir « Wave » sans payer ne doit
jamais créditer le portefeuille du coursier ; les moyens non branchés sont
fermés ; un retrait négatif est refusé.
`manage.py test apps.payments.tests.test_payment_hole`
"""
from decimal import Decimal

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.payments.models import Wallet
from apps.services.models import PaymentMethod, ServiceRequest
from apps.services.tests.test_security import deliver_fully
from apps.services.tests.test_status_transitions import make_courier, make_delivery, mark_paid

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
ORDER = {
    "pickup_address": "Djélibougou", "pickup_location": {"lat": 12.674, "lng": -7.977},
    "delivery_address": "Zone Industrielle", "delivery_location": {"lat": 12.635, "lng": -7.972},
}


class UnpaidElectronicOrderTests(TestCase):
    """Prix de jour 1 925 F → commission 400 F, net 1 525 F."""

    def setUp(self):
        self.client_user = User.objects.create_user(phone="+22370000500", user_type="client")
        self.courier = make_courier()

    def balance(self):
        return Wallet.objects.get(user=self.courier.user).balance

    def test_wave_choisi_mais_jamais_paye_compte_comme_especes(self):
        deliver_fully(make_delivery(self.client_user, payment_method=PaymentMethod.WAVE), self.courier)
        self.assertEqual(self.balance(), Decimal("-400"))  # le coursier doit la commission

    def test_wave_paye_credite_le_net(self):
        order = make_delivery(self.client_user, payment_method=PaymentMethod.WAVE)
        mark_paid(order)
        deliver_fully(order, self.courier)
        self.assertEqual(self.balance(), Decimal("1525"))


@override_settings(CACHES=LOCMEM_CACHE)
class EnabledPaymentMethodsTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(phone="+22370000501", user_type="client")
        self.api = APIClient()
        self.api.force_authenticate(self.client_user)

    def order(self, method):
        return self.api.post("/api/v1/services/", {**ORDER, "payment_method": method}, format="json")

    def test_par_defaut_especes_et_mobile_money_au_coursier(self):
        methods = self.api.get("/api/v1/payments/methods/").data["methods"]
        self.assertEqual([m["value"] for m in methods], ["cash", "momo_courier"])
        self.assertEqual(self.order("cash").status_code, 201)
        self.assertEqual(self.order("momo_courier").status_code, 201)
        for method in ("wave", "orange_money", "mtn_momo", "stripe"):
            self.assertEqual(self.order(method).status_code, 400, method)
        self.assertEqual(ServiceRequest.objects.count(), 2)

    @override_settings(PAYMENT_METHODS_ENABLED=["cash", "wave"])
    def test_moyen_ouvert_par_reglage(self):
        methods = self.api.get("/api/v1/payments/methods/").data["methods"]
        self.assertEqual([m["value"] for m in methods], ["cash", "wave"])
        self.assertEqual(self.order("wave").status_code, 201)

    def test_initiation_d_un_moyen_ferme_refusee(self):
        order = make_delivery(self.client_user)
        payload = {"provider": "wave", "phone_number": "+22370000501", "service_request_id": str(order.pk)}
        self.assertEqual(self.api.post("/api/v1/payments/initiate/", payload, format="json").status_code, 400)


@override_settings(CACHES=LOCMEM_CACHE)
class WithdrawalAmountTests(TestCase):
    def test_retrait_negatif_ou_nul_refuse(self):
        courier = make_courier()
        Wallet.objects.create(user=courier.user, balance=Decimal("1000"))
        api = APIClient()
        api.force_authenticate(courier.user)
        for amount in ("-5000", "0"):
            data = {"amount": amount, "provider": "orange_money", "phone_number": "+22371000001"}
            self.assertEqual(api.post("/api/v1/payments/withdrawals/", data, format="json").status_code, 400)
        self.assertFalse(courier.user.wallet.withdrawals.exists())
