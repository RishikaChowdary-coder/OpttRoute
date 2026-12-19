import asyncio

from app.models import UserRole
from app.realtime import Client, ConnectionManager


class FakeSocket:
    def __init__(self):
        self.messages = []
    async def send_json(self, value):
        self.messages.append(value)


def test_realtime_events_are_scoped_by_role_and_order():
    manager = ConnectionManager()
    dispatcher, rider, customer, unrelated_customer = (FakeSocket() for _ in range(4))
    manager.clients.update({
        Client(dispatcher, "dispatcher", UserRole.DISPATCHER.value),
        Client(rider, "rider", UserRole.RIDER.value, rider_id="rider-1", delivery_run_id="run-1"),
        Client(customer, "customer", UserRole.CUSTOMER.value, customer_id="c-1", order_id="order-1"),
        Client(unrelated_customer, "customer-2", UserRole.CUSTOMER.value, customer_id="c-2", order_id="order-2"),
    })

    asyncio.run(manager.publish("gps.position", {"latitude": 17.4, "longitude": 78.4},
        rider_ids={"rider-1"}, delivery_run_ids={"run-1"}, order_ids={"order-1"}))

    assert len(dispatcher.messages) == 1
    assert len(rider.messages) == 1
    assert len(customer.messages) == 1
    assert unrelated_customer.messages == []
    assert customer.messages[0]["type"] == "gps.position"
