"""Process-local WebSocket manager with role and ownership scoped delivery."""
from dataclasses import dataclass
import asyncio
import json
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select

from app.database import SessionLocal
from app.models import Customer, DeliveryPlanVersion, PlanRiderAssignment, Rider, User, UserRole
from app.security import decode_access_token

logger = logging.getLogger(__name__)
router = APIRouter()


@dataclass(eq=False)
class Client:
    socket: WebSocket
    user_id: str
    role: str
    rider_id: str | None = None
    customer_id: str | None = None
    order_id: str | None = None
    delivery_run_id: str | None = None


class ConnectionManager:
    def __init__(self):
        self.clients: set[Client] = set()

    async def connect(self, client: Client):
        await client.socket.accept()
        self.register(client)

    def register(self, client: Client):
        self.clients.add(client)

    def disconnect(self, client: Client):
        self.clients.discard(client)

    async def publish(self, event_type: str, data: dict, *, rider_ids: set[str] | None = None,
                      delivery_run_ids: set[str] | None = None, order_ids: set[str] | None = None):
        envelope = {"type": event_type, "data": data}
        dead = []
        for client in tuple(self.clients):
            allowed = client.role in {UserRole.DISPATCHER.value, UserRole.HUB_INSPECTOR.value}
            if client.role == UserRole.RIDER.value:
                allowed = bool((rider_ids and client.rider_id in rider_ids) or
                               (delivery_run_ids and client.delivery_run_id in delivery_run_ids))
            elif client.role == UserRole.CUSTOMER.value:
                allowed = bool(order_ids and client.order_id in order_ids)
            if not allowed:
                continue
            try:
                await client.socket.send_json(envelope)
            except (RuntimeError, WebSocketDisconnect):
                dead.append(client)
        for client in dead:
            self.disconnect(client)


manager = ConnectionManager()


@router.websocket("/api/v1/ws")
async def operational_updates(websocket: WebSocket):
    # Browser WebSocket APIs cannot set Authorization headers. Receive credentials in
    # the first frame instead of the URL, which is commonly recorded in access logs.
    await websocket.accept()
    try:
        first_frame = await asyncio.wait_for(websocket.receive_text(), timeout=10)
        if len(first_frame) > 4096:
            await websocket.close(code=4400, reason="Invalid authentication frame")
            return
        auth_message = json.loads(first_frame)
        token = auth_message.get("token") if isinstance(auth_message, dict) else None
    except (asyncio.TimeoutError, json.JSONDecodeError, RuntimeError, WebSocketDisconnect):
        await websocket.close(code=4401, reason="Authentication required")
        return
    if not isinstance(token, str) or not token:
        await websocket.close(code=4401, reason="Authentication required")
        return
    try:
        token_claims = decode_access_token(token)
        subject = token_claims.get("sub")
        expires_at = float(token_claims.get("exp", 0))
    except ValueError:
        subject, expires_at = None, 0
    if not subject or expires_at <= time.time():
        await websocket.close(code=4401, reason="Invalid session")
        return
    with SessionLocal() as db:
        user = db.get(User, subject)
        if user is None or not user.is_active:
            await websocket.close(code=4401, reason="Invalid session")
            return
        client = Client(socket=websocket, user_id=user.id, role=user.role)
        if user.role == UserRole.CUSTOMER.value:
            customer = db.scalar(select(Customer).where(Customer.user_id == user.id))
            requested_order = websocket.query_params.get("order_id")
            if customer is None or not requested_order:
                await websocket.close(code=4403, reason="Customer order scope required")
                return
            from app.models import Order
            order = db.get(Order, requested_order)
            if order is None or order.customer_id != customer.id:
                await websocket.close(code=4403, reason="Order access denied")
                return
            client.customer_id, client.order_id = customer.id, order.id
        elif user.role == UserRole.RIDER.value:
            rider = db.scalar(select(Rider).where(Rider.user_id == user.id))
            if rider is None:
                await websocket.close(code=4403, reason="Rider profile required")
                return
            client.rider_id = rider.id
            requested_run = websocket.query_params.get("delivery_run_id")
            if requested_run:
                assigned = db.scalar(select(PlanRiderAssignment.id).join(
                    DeliveryPlanVersion, DeliveryPlanVersion.id == PlanRiderAssignment.plan_version_id).where(
                    PlanRiderAssignment.rider_id == rider.id,
                    PlanRiderAssignment.delivery_run_id == requested_run,
                    DeliveryPlanVersion.status == "approved"))
                if assigned is None:
                    await websocket.close(code=4403, reason="Run access denied")
                    return
                client.delivery_run_id = requested_run
    try:
        manager.register(client)
        await websocket.send_json({"type": "connection.ready", "data": {"role": client.role}})
        while True:
            # Keep a socket alive only until the bearer token expires.
            remaining = expires_at - time.time()
            if remaining <= 0:
                await websocket.close(code=4401, reason="Session expired")
                break
            try:
                # Post-auth client frames are not commands. A timeout enforces token expiry.
                await asyncio.wait_for(websocket.receive_text(), timeout=remaining)
            except asyncio.TimeoutError:
                await websocket.close(code=4401, reason="Session expired")
                break
    except WebSocketDisconnect:
        pass
    except RuntimeError:
        logger.debug("WebSocket disconnected during update handling")
    finally:
        manager.disconnect(client)
