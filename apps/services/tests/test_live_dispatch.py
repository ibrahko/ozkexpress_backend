"""
Alerte en direct : une demande créée, acceptée ou annulée prévient aussitôt
les coursiers (livraisons) ou chauffeurs (courses) connectés.
"""
import asyncio

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.layers import get_channel_layer
from django.test import TestCase, TransactionTestCase
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.services.dispatch import dispatch_group
from apps.services.models import RideRequest
from apps.services.tests.test_status_transitions import (
    DROPOFF, PICKUP, make_courier, make_delivery,
)
from apps.tracking.tests.test_tracking_privacy import open_socket, run

DELIVERY = {
    "pickup_address": "Djélibougou", "pickup_location": {"lat": 12.674, "lng": -7.977},
    "delivery_address": "Zone Industrielle", "delivery_location": {"lat": 12.635, "lng": -7.972},
    "delivery_contact_name": "Issa", "delivery_contact_phone": "+22370400099",
    "package_size": "small", "payment_method": "cash", "assignment_type": "broadcast",
}


class Listener:
    """Canal abonné au groupe d'alerte des coursiers ou des chauffeurs."""

    def __init__(self, kind):
        self.layer = get_channel_layer()
        self.channel = async_to_sync(self.layer.new_channel)()
        async_to_sync(self.layer.group_add)(dispatch_group(kind), self.channel)

    def messages(self):
        async def drain():
            out = []
            while True:
                try:
                    out.append(await asyncio.wait_for(self.layer.receive(self.channel), 0.05))
                except asyncio.TimeoutError:
                    return out
        return async_to_sync(drain)()


class AnnounceTests(TestCase):
    def setUp(self):
        self.client_user = User.objects.create_user(phone="+22370700001", user_type="client")
        self.couriers, self.drivers = Listener("courier"), Listener("driver")

    def test_nouvelle_livraison_annoncee_aux_coursiers_seulement(self):
        api = APIClient()
        api.force_authenticate(self.client_user)
        with self.captureOnCommitCallbacks(execute=True):
            res = api.post("/api/v1/services/", DELIVERY, format="json")
        self.assertEqual(res.status_code, 201, res.data)
        self.assertEqual(self.couriers.messages(), [{"type": "requests.changed"}])
        self.assertEqual(self.drivers.messages(), [])

    def test_acceptation_et_annulation_annoncees(self):
        with self.captureOnCommitCallbacks(execute=True):
            accepted = make_delivery(self.client_user)
            cancelled = make_delivery(self.client_user)
        self.couriers.messages()  # créations
        with self.captureOnCommitCallbacks(execute=True):
            accepted.accept(make_courier("+22371700001", "LD-0001-MD"))
            cancelled.cancel()
        self.assertEqual(len(self.couriers.messages()), 2)

    def make_ride(self, **extra):
        return RideRequest.objects.create(
            client=self.client_user, pickup_address="Djélibougou", pickup_location=PICKUP,
            dropoff_address="Zone Industrielle", dropoff_location=DROPOFF, **extra,
        )

    def test_course_a_moto_annoncee_aux_coursiers(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.make_ride()
        self.assertEqual(len(self.couriers.messages()), 1)
        self.assertEqual(self.drivers.messages(), [])

    def test_chauffeur_prive_annonce_aux_chauffeurs(self):
        with self.captureOnCommitCallbacks(execute=True):
            self.make_ride(client_has_own_vehicle=True)
        self.assertEqual(len(self.drivers.messages()), 1)
        self.assertEqual(self.couriers.messages(), [])


class CourierSocketAlertTests(TransactionTestCase):
    def test_coursier_connecte_alerte_a_la_creation(self):
        courier_user = make_courier("+22371700002", "LD-0002-MD").user
        client_user = User.objects.create_user(phone="+22370700002", user_type="client")

        async def scenario():
            ws = await open_socket(courier_user)
            await database_sync_to_async(make_delivery)(client_user)
            message = await ws.receive_json_from(timeout=2)
            await ws.disconnect()
            return message
        self.assertEqual(run(scenario), {"type": "requests.changed"})
