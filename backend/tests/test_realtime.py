import asyncio

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.database import Base
from app.main import app
from app.models import UserRole
from app.realtime import Client, ConnectionManager
from app.security import create_access_token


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


def test_websocket_auth_token_is_sent_in_first_frame_not_url(tmp_path, monkeypatch):
    from app.models import User
    import app.realtime as realtime

    engine = create_engine(f"sqlite:///{tmp_path / 'realtime.db'}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    with sessions.begin() as db:
        db.add(User(id="qa-dispatcher", email="ws@example.invalid", full_name="WS QA",
                    password_hash="unused", role=UserRole.DISPATCHER.value))
    monkeypatch.setattr(realtime, "SessionLocal", sessions)
    token, _ = create_access_token("qa-dispatcher", UserRole.DISPATCHER.value)

    try:
        with TestClient(app) as client:
            # Query-string credentials are ignored and cannot authenticate a socket.
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(f"/api/v1/ws?token={token}") as socket:
                    socket.send_json({})
            # The same bearer credential works in the initial frame.
            with client.websocket_connect("/api/v1/ws") as socket:
                socket.send_json({"token": token})
                assert socket.receive_json() == {"type": "connection.ready", "data": {"role": "dispatcher"}}
    finally:
        engine.dispose()
