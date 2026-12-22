"""
Paiement direct au coursier (Mobile Money) : numéro vérifié par le back-office,
« Paiement reçu » obligatoire avant « Livré », commission due comme pour les
espèces, plafond de dette et règlements saisis au back-office.
`manage.py test apps.payments.tests.test_momo_courier`
"""
from decimal import Decimal

from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.payments.models import CommissionSettlement, SettlementMethod, Wallet
from apps.services.models import PaymentMethod, RequestStatus
from apps.services.tests.test_security import deliver_fully
from apps.services.tests.test_status_transitions import make_courier, make_delivery
from core.exceptions import BusinessLogicError

LOCMEM_CACHE = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def with_verified_momo(courier, phone="+22376000099"):
    courier.momo_provider, courier.momo_phone = "orange_money", phone
    courier.save(update_fields=["momo_provider", "momo_phone"])
    courier.verify_momo()
    return courier


@override_settings(CACHES=LOCMEM_CACHE)
class MomoNumberTests(TestCase):
    def setUp(self):
        self.courier = make_courier()
        self.api = APIClient()
        self.api.force_authenticate(self.courier.user)

    def patch(self, **data):
        return self.api.patch("/api/v1/couriers/me/", data, format="json")

    def test_numero_normalise_et_non_verifie(self):
        response = self.patch(momo_provider="wave", momo_phone="76 12 34 56")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["momo_phone"], "+22376123456")
        self.assertFalse(response.data["momo_verified"])

    def test_numero_invalide_refuse(self):
        self.assertEqual(self.patch(momo_provider="wave", momo_phone="12345").status_code, 400)

    def test_changer_de_numero_annule_la_verification(self):
        with_verified_momo(self.courier)
        self.assertTrue(self.api.get("/api/v1/couriers/me/").data["momo_verified"])
        self.assertFalse(self.patch(momo_phone="+22376000098").data["momo_verified"])

    def test_verification_impossible_sans_numero(self):
        with self.assertRaises(BusinessLogicError):
            self.courier.verify_momo()


@override_settings(CACHES=LOCMEM_CACHE)
class MomoCourierOrderTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(phone="+22370000600", user_type="client", first_name="Awa")
        self.courier = make_courier()
        self.api = APIClient()

    def as_user(self, user):
        self.api.force_authenticate(user)
        return self.api

    def act(self, order, action):
        data = {"code": order.delivery_code} if action == "deliver" else {}
        return self.as_user(self.courier.user).post(f"/api/v1/services/{order.pk}/{action}/", data, format="json")

    def test_coursier_sans_numero_verifie_ne_voit_ni_n_accepte(self):
        order = make_delivery(self.client_user, payment_method=PaymentMethod.MOMO_COURIER)
        available = self.as_user(self.courier.user).get("/api/v1/services/available/").data
        self.assertNotIn(str(order.pk), [str(o["id"]) for o in available])
        response = self.act(order, "accept")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["error"]["code"], "momo_required")

    def test_le_client_voit_ou_payer_apres_acceptation(self):
        with_verified_momo(self.courier)
        order = make_delivery(self.client_user, payment_method=PaymentMethod.MOMO_COURIER)
        self.assertEqual(self.act(order, "accept").status_code, 200)
        momo = self.as_user(self.client_user).get(f"/api/v1/services/{order.pk}/").data["courier_momo"]
        self.assertEqual(momo["phone"], "+22376000099")
        self.assertEqual(momo["provider_label"], "Orange Money")

    def test_paiement_recu_obligatoire_avant_livre(self):
        with_verified_momo(self.courier)
        order = make_delivery(self.client_user, payment_method=PaymentMethod.MOMO_COURIER)
        for action in ("accept", "pickup", "start"):
            self.assertEqual(self.act(order, action).status_code, 200)
        response = self.act(order, "deliver")
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.data["error"]["code"], "payment_not_confirmed")
        self.assertEqual(self.act(order, "payment_received").status_code, 200)
        self.assertEqual(self.act(order, "deliver").status_code, 200)
        order.refresh_from_db()
        self.assertEqual(order.status, RequestStatus.DELIVERED)
        # Payé au coursier : il doit la commission, comme pour des espèces
        self.assertEqual(Wallet.objects.get(user=self.courier.user).balance, Decimal("-400"))

    def test_pas_de_paiement_recu_pour_une_commande_payee_a_ozk(self):
        order = make_delivery(self.client_user, payment_method=PaymentMethod.WAVE)
        order.accept(self.courier)
        self.assertEqual(self.act(order, "payment_received").status_code, 400)

    def test_attribution_directe_a_un_coursier_sans_mobile_money_refusee(self):
        payload = {
            "pickup_address": "A", "pickup_location": {"lat": 12.674, "lng": -7.977},
            "delivery_address": "B", "delivery_location": {"lat": 12.635, "lng": -7.972},
            "payment_method": "momo_courier", "assignment_type": "direct",
            "preferred_courier": str(self.courier.pk),
        }
        response = self.as_user(self.client_user).post("/api/v1/services/", payload, format="json")
        self.assertEqual(response.status_code, 400)


@override_settings(CACHES=LOCMEM_CACHE, COMMISSION_DEBT_LIMIT=1000)
class CommissionDebtTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(phone="+22370000601", user_type="client")
        self.courier = make_courier()
        self.wallet = Wallet.objects.create(user=self.courier.user)
        self.api = APIClient()
        self.api.force_authenticate(self.courier.user)

    def go_online(self):
        return self.api.post("/api/v1/couriers/go_online/")

    def test_dette_jusqu_au_plafond_toleree(self):
        for _ in range(2):  # 2 × 400 F = 800 F ≤ 1 000 F
            deliver_fully(make_delivery(self.client_user), self.courier)
        self.assertEqual(self.go_online().status_code, 200)

    def test_au_dela_du_plafond_le_coursier_est_bloque(self):
        for _ in range(3):  # 1 200 F > 1 000 F
            deliver_fully(make_delivery(self.client_user), self.courier)
        response = self.go_online()
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.data["error"]["code"], "commission_debt")
        self.assertEqual(self.api.get("/api/v1/services/available/").status_code, 403)
        order = make_delivery(self.client_user)
        self.assertEqual(self.api.post(f"/api/v1/services/{order.pk}/accept/").status_code, 403)
        wallet = self.api.get("/api/v1/payments/wallet/").data
        self.assertEqual(Decimal(wallet["commission_debt"]), Decimal("1200"))
        self.assertEqual(wallet["debt_limit"], 1000)

    def test_un_reglement_debloque_sans_toucher_aux_gains(self):
        for _ in range(3):
            deliver_fully(make_delivery(self.client_user), self.courier)
        earned = Wallet.objects.get(pk=self.wallet.pk).total_earned
        CommissionSettlement.objects.create(wallet=self.wallet, amount=Decimal("1200"), method=SettlementMethod.WAVE)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("0"))
        self.assertEqual(self.wallet.total_earned, earned)
        self.assertEqual(self.go_online().status_code, 200)


class SettlementBackOfficeTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(phone="+22370000602", password="Admin-2026!")
        self.client.force_login(self.admin)
        self.wallet = Wallet.objects.create(user=make_courier().user, balance=Decimal("-2000"))

    def test_pages_du_back_office(self):
        for url in (
            "/admin/payments/commissionsettlement/",
            "/admin/payments/commissionsettlement/add/",
            "/admin/payments/wallet/?debt=over",
            "/admin/couriers/courier/?todo=momo",
        ):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_saisie_d_un_reglement_credite_le_portefeuille(self):
        data = {"wallet": str(self.wallet.pk), "amount": "1500", "method": "orange_money", "reference": "OM123"}
        response = self.client.post("/admin/payments/commissionsettlement/add/", data)
        self.assertEqual(response.status_code, 302)
        settlement = CommissionSettlement.objects.get()
        self.assertEqual(settlement.recorded_by, self.admin)
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("-500"))

    def test_un_reglement_ne_se_modifie_ni_ne_se_supprime(self):
        settlement = CommissionSettlement.objects.create(wallet=self.wallet, amount=Decimal("500"), method="cash")
        url = f"/admin/payments/commissionsettlement/{settlement.pk}/change/"
        self.client.post(url, {"wallet": str(self.wallet.pk), "amount": "99999", "method": "cash"})
        self.client.post(f"/admin/payments/commissionsettlement/{settlement.pk}/delete/", {"post": "yes"})
        settlement.refresh_from_db()
        self.assertEqual(settlement.amount, Decimal("500"))
        self.wallet.refresh_from_db()
        self.assertEqual(self.wallet.balance, Decimal("-1500"))  # crédité une seule fois
