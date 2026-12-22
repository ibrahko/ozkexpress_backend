"""
Urgence n°6 — suivi GPS : personne ne lit ni ne falsifie la position d'une
commande qui n'est pas la sienne, et la carte « à proximité » n'expose plus
les comptes des coursiers.
"""
from asgiref.sync import async_to_sync
from channels.testing import WebsocketCommunicator
from django.test import TestCase, TransactionTestCase, override_settings
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.services.tests.test_status_transitions import make_courier, make_delivery
from apps.tracking.consumers import TrackingConsumer
from apps.tracking.models import LocationHistory
from apps.workforce.models import WorkerStatus

NOTHING = 0.2  # secondes d'attente pour vérifier qu'aucun message n'arrive


def make_client(phone):
    return User.objects.create_user(phone=phone, user_type="client", first_name="Awa", last_name="Diarra")


async def open_socket(user):
    """Connexion WebSocket de test au consumer de suivi, au nom de `user`."""
    ws = WebsocketCommunicator(TrackingConsumer.as_asgi(), "/ws/tracking/")
    ws.scope["user"] = user
    connected, _ = await ws.connect()
    assert connected
    return ws


def run(scenario):
    """Exécute un scénario async dans une seule boucle d'événements."""
    return async_to_sync(scenario)()


class TrackingSocketTests(TransactionTestCase):
    # Le consumer ferme les connexions DB entre deux messages (close_old_connections) :
    # il faut de vraies transactions, pas celles de TestCase.
    def setUp(self):
        self.client_user = make_client("+22370100001")
        self.courier = make_courier("+22371100001", "TR-0001-MD")
        self.delivery = make_delivery(self.client_user)
        self.delivery.accept(self.courier)
        self.rid = str(self.delivery.pk)
        self.stranger = make_client("+22370100002")
        self.other_courier = make_courier("+22371100002", "TR-0002-MD")

    async def follow(self, user):
        ws = await open_socket(user)
        await ws.send_json_to({"type": "subscribe.tracking", "request_id": self.rid})
        return ws, await ws.receive_json_from(timeout=2)

    async def send_position(self, user, **extra):
        ws = await open_socket(user)
        await ws.send_json_to({"type": "location.update", "lat": 12.65, "lng": -7.99,
                               "request_id": self.rid, **extra})
        return ws

    def test_client_de_la_commande_recoit_la_position_du_coursier(self):
        async def scenario():
            follower, answer = await self.follow(self.client_user)
            worker = await self.send_position(self.courier.user)
            update = await follower.receive_json_from(timeout=2)
            await worker.disconnect(); await follower.disconnect()
            return answer, update
        answer, update = run(scenario)
        self.assertEqual(answer["type"], "subscribed")
        self.assertEqual((update["type"], update["lat"]), ("location.update", 12.65))

    def test_position_sans_identifiant_rattachee_a_la_mission_en_cours(self):
        async def scenario():
            follower, _ = await self.follow(self.client_user)
            worker = await open_socket(self.courier.user)
            await worker.send_json_to({"type": "location.update", "lat": 12.66, "lng": -7.98})  # ancienne app
            update = await follower.receive_json_from(timeout=2)
            await worker.disconnect(); await follower.disconnect()
            return update
        self.assertEqual(run(scenario)["lat"], 12.66)
        self.assertEqual(LocationHistory.objects.filter(service_request=self.delivery).count(), 1)

    def test_sans_mission_en_cours_la_position_n_est_pas_diffusee(self):
        async def scenario():
            worker = await open_socket(self.other_courier.user)
            await worker.send_json_to({"type": "location.update", "lat": 12.66, "lng": -7.98})
            silent = await worker.receive_nothing(timeout=NOTHING)
            await worker.disconnect()
            return silent
        self.assertTrue(run(scenario))
        point = LocationHistory.objects.get(worker_user=self.other_courier.user)
        self.assertIsNone(point.service_request_id)
        self.assertIsNone(point.ride_request_id)

    def test_positions_trop_rapprochees_ignorees(self):
        async def scenario():
            follower, _ = await self.follow(self.client_user)
            worker = await self.send_position(self.courier.user)
            first = await follower.receive_json_from(timeout=2)
            await worker.send_json_to({"type": "location.update", "lat": 12.70, "lng": -7.99,
                                       "request_id": self.rid})
            silent = await follower.receive_nothing(timeout=NOTHING)
            await worker.disconnect(); await follower.disconnect()
            return first, silent
        first, silent = run(scenario)
        self.assertEqual(first["lat"], 12.65)
        self.assertTrue(silent)  # la 2e position, envoyée aussitôt, n'est ni diffusée...
        self.assertEqual(LocationHistory.objects.filter(service_request=self.delivery).count(), 1)  # ...ni enregistrée

    def test_un_inconnu_ne_peut_pas_suivre_la_commande(self):
        async def scenario():
            spy, answer = await self.follow(self.stranger)
            worker = await self.send_position(self.courier.user)
            silent = await spy.receive_nothing(timeout=NOTHING)
            await worker.disconnect(); await spy.disconnect()
            return answer, silent
        answer, silent = run(scenario)
        self.assertEqual(answer["type"], "error")
        self.assertTrue(silent)

    def test_un_autre_coursier_ne_peut_pas_falsifier_la_position(self):
        async def scenario():
            follower, _ = await self.follow(self.client_user)
            intruder = await self.send_position(self.other_courier.user, lat=14.0)
            silent = await follower.receive_nothing(timeout=NOTHING)
            await intruder.disconnect(); await follower.disconnect()
            return silent
        self.assertTrue(run(scenario))
        self.assertFalse(LocationHistory.objects.filter(service_request=self.delivery).exists())

    def test_un_client_ne_peut_pas_envoyer_de_position(self):
        async def scenario():
            follower, _ = await self.follow(self.client_user)
            faker = await self.send_position(self.stranger, lat=14.0)
            refused = await faker.receive_json_from(timeout=2)
            silent = await follower.receive_nothing(timeout=NOTHING)
            await faker.disconnect(); await follower.disconnect()
            return refused, silent
        refused, silent = run(scenario)
        self.assertEqual(refused["type"], "error")
        self.assertTrue(silent)
        self.assertFalse(LocationHistory.objects.filter(worker_user=self.stranger).exists())

    def test_identifiant_de_commande_invalide_ne_casse_pas_la_connexion(self):
        async def scenario():
            worker = await self.send_position(self.courier.user, request_id="pas-un-uuid")
            await worker.send_json_to({"type": "ping"})
            answer = await worker.receive_json_from(timeout=2)
            await worker.disconnect()
            return answer
        self.assertEqual(run(scenario)["type"], "pong")

    def test_coupure_reseau_garde_le_coursier_en_ligne(self):
        user = self.other_courier.user
        self.other_courier.go_online()

        async def scenario():
            ws = await open_socket(user)
            await ws.disconnect()
        run(scenario)
        self.other_courier.refresh_from_db()
        self.assertEqual(self.other_courier.status, WorkerStatus.ONLINE)

    def test_coupure_reseau_en_pleine_course_garde_le_coursier_occupe(self):
        user = self.courier.user
        self.courier.refresh_from_db()
        self.assertEqual(self.courier.status, WorkerStatus.BUSY)

        async def scenario():
            ws = await open_socket(user)
            await ws.disconnect()
        run(scenario)
        self.courier.refresh_from_db()
        self.assertEqual(self.courier.status, WorkerStatus.BUSY)


@override_settings(NEARBY_MAX_RADIUS_KM=10)
class TrackingRestTests(TestCase):
    URL = "/api/v1/tracking/nearby/"

    def setUp(self):
        self.api = APIClient()
        self.client_user = make_client("+22370200001")
        self.courier = make_courier("+22371200001", "TR-1001-MD")
        self.courier.user.first_name, self.courier.user.last_name = "Moussa", "Traoré"
        self.courier.user.save()
        self.courier.go_online()
        self.courier.update_location(12.65432, -7.98765)
        far = make_courier("+22371200002", "TR-1002-MD")  # ~60 km plus loin
        far.go_online()
        far.update_location(13.2, -7.98)

    def nearby(self, user, **params):
        self.api.force_authenticate(user)
        return self.api.get(self.URL, {"lat": 12.65, "lng": -7.99, "type": "courier", **params})

    def test_position_reservee_aux_coursiers_et_chauffeurs(self):
        self.api.force_authenticate(self.client_user)
        res = self.api.post("/api/v1/tracking/location/", {"lat": 12.6, "lng": -8.0})
        self.assertEqual(res.status_code, 403)

    def test_carte_reservee_aux_clients(self):
        self.assertEqual(self.nearby(self.courier.user).status_code, 403)

    def test_carte_renvoie_l_identifiant_coursier_et_une_position_arrondie(self):
        res = self.nearby(self.client_user, radius=500)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["count"], 1)  # rayon plafonné à 10 km
        worker = res.data["workers"][0]
        self.assertEqual(worker["id"], str(self.courier.id))
        self.assertEqual((worker["lat"], worker["lng"]), (12.654, -7.988))
        self.assertEqual(worker["name"], "Moussa T.")

    def test_position_trop_ancienne_masquee(self):
        from datetime import timedelta
        from django.utils import timezone
        from apps.couriers.models import Courier
        Courier.objects.filter(pk=self.courier.pk).update(
            last_location_update=timezone.now() - timedelta(minutes=6))
        self.assertEqual(self.nearby(self.client_user).data["count"], 0)

    def test_parametres_invalides_renvoient_400(self):
        self.api.force_authenticate(self.client_user)
        self.assertEqual(self.api.get(self.URL, {"lat": "abc", "lng": -8}).status_code, 400)
        self.assertEqual(self.api.get(self.URL).status_code, 400)

