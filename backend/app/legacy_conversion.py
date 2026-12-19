"""Promote the losslessly archived subset that has an unambiguous active representation.

This is a separate, repeatable second stage. It never reads/writes the legacy source and
never edits archive rows. Crosswalk-dependent route/facility/GPS/POD data remains blocked.
"""
from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from pathlib import Path
from urllib.parse import make_url
import os

from app.models import (
    Customer, DailyOrderSnapshot, DeliveryEvent, DeliveryTask, LegacyIdMapping,
    LegacyMigrationRun, LegacyOperationalConversionRecord, LegacyOperationalConversionRun,
    Order, OrderFinalizationBatch, OrderItem, Product, Rider, User,
)

logger = logging.getLogger("optroute.legacy_conversion")
NAMESPACE = uuid.UUID("1a2d35f8-3970-4dbf-9694-9442fb7c982a")
ORDER_STATUS = {
    # Historic plans are kept in archive; without active route/plan conversion, don't
    # surface their in-flight state as a current live delivery.
    "draft": "received", "locked": "received", "planned": "received", "published": "received",
    "in_delivery": "received", "completed": "delivered", "failed": "exception", "cancelled": "cancelled",
}
EVENT_OUTCOME = {"delivered": "delivered", "completed": "delivered", "success": "delivered",
                 "failed": "failed", "attempted": "attempted"}


class LegacyConversionError(RuntimeError):
    pass


def _uuid(key: str) -> str:
    return str(uuid.uuid5(NAMESPACE, key))


def _decode(value: Any) -> Any:
    if isinstance(value, dict):
        kind = value.get("__type__")
        raw = value.get("value")
        if kind == "date":
            return date.fromisoformat(raw)
        if kind == "datetime":
            return datetime.fromisoformat(raw)
        if kind == "time":
            from datetime import time
            return time.fromisoformat(raw)
        if kind == "decimal":
            return Decimal(raw)
        if kind == "bytes_base64":
            import base64
            return base64.b64decode(raw)
        if kind == "uuid":
            return uuid.UUID(raw)
        return {key: _decode(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_decode(item) for item in value]
    return value


def _archive_record(table: str, pk: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    pk_json = json.dumps(pk, sort_keys=True, separators=(",", ":"))
    row_json = json.dumps(row, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return {"source_table": table, "source_pk_json": pk_json, "row": _decode(row), "row_json": row_json}


def convert_archived_operational_data(
    target: Engine, migration_id: str, mapping_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Import unambiguous customer/product/rider/order/task/event records transactionally.

    Supported explicit mapping: ``{"customer_address_ids": {"<customer id>": <address id>}}``
    when a legacy customer has multiple addresses. No coordinates or permanent routes are inferred.
    """
    config = mapping_config or {}
    if set(config) - {"customer_address_ids"}:
        raise LegacyConversionError("Unsupported conversion mapping field; review the mapping contract.")
    address_choices = config.get("customer_address_ids", {})
    if not isinstance(address_choices, dict):
        raise LegacyConversionError("customer_address_ids must be an object keyed by legacy customer ID.")
    try:
        address_map = {str(k): int(v) for k, v in address_choices.items()}
    except (TypeError, ValueError) as exc:
        raise LegacyConversionError("Customer/address mappings must use integer legacy IDs.") from exc
    config_json = json.dumps(config, sort_keys=True, separators=(",", ":"))
    config_hash = hashlib.sha256(config_json.encode()).hexdigest()
    migration_id = str(uuid.UUID(migration_id))
    factory = sessionmaker(bind=target, expire_on_commit=False)

    try:
        with factory.begin() as db:
            migration = db.get(LegacyMigrationRun, migration_id)
            if migration is None or migration.status != "completed":
                raise LegacyConversionError("A completed immutable archive run is required before conversion.")
            run = db.scalar(select(LegacyOperationalConversionRun).where(
                LegacyOperationalConversionRun.migration_run_id == migration_id,
                LegacyOperationalConversionRun.mapping_fingerprint == config_hash,
            ))
            if run and run.status == "completed":
                return json.loads(run.summary_json)
            if run is not None:
                raise LegacyConversionError("An incomplete conversion audit exists; restore the staged target backup before retry.")
            run_id = _uuid(f"conversion:{migration_id}:{config_hash}")
            run = LegacyOperationalConversionRun(id=run_id, migration_run_id=migration_id,
                mapping_fingerprint=config_hash, status="running", summary_json="{}")
            db.add(run)
            db.flush()

            rows: dict[str, list[dict[str, Any]]] = {}
            from app.models import LegacyRecordArchive
            archived = db.scalars(select(LegacyRecordArchive).where(
                LegacyRecordArchive.migration_run_id == migration_id).order_by(
                    LegacyRecordArchive.source_table, LegacyRecordArchive.source_pk_json)).all()
            if not archived:
                raise LegacyConversionError("The completed archive has no source rows.")
            for item in archived:
                if hashlib.sha256(item.row_json.encode()).hexdigest() != item.row_sha256:
                    raise LegacyConversionError("An archived row checksum is invalid; no conversion was performed.")
                rows.setdefault(item.source_table, []).append(_archive_record(
                    item.source_table, json.loads(item.source_pk_json), json.loads(item.row_json)))

            outcomes: dict[tuple[str, str], tuple[str, str | None, str | None, str]] = {}
            for table, entries in rows.items():
                for entry in entries:
                    outcomes[(table, entry["source_pk_json"])] = (
                        "blocked", None, None, "No active conversion is defined; source remains intact in archive.")

            for entry in rows.get("users", []):
                user_id = str(entry["row"]["id"])
                if db.get(User, user_id) is not None:
                    outcomes[("users", entry["source_pk_json"])] = (
                        "converted", "users", user_id, "User identity/password hash imported in the archive stage.")

            def converted(table: str, entry: dict[str, Any], target_table: str, target_id: str, reason: str):
                key = (table, entry["source_pk_json"])
                outcomes[key] = ("converted", target_table, target_id, reason)
                db.add(LegacyIdMapping(id=_uuid(f"map:{run_id}:{table}:{entry['source_pk_json']}:{target_table}"),
                    migration_run_id=migration_id, source_table=table,
                    source_pk_json=entry["source_pk_json"], target_table=target_table,
                    target_pk=target_id, mapping_reason=reason[:240]))

            # Products retain their source IDs, SKU and unit. No packet conversion is invented.
            products: dict[int, Product] = {}
            for entry in rows.get("products", []):
                r = entry["row"]
                try:
                    product = Product(id=str(r["id"]), sku=r["sku"], name=r["name"],
                                      quantity_unit=r["unit"], is_active=bool(r["active"]))
                    db.add(product); db.flush()
                    products[int(r["id"])] = product
                    converted("products", entry, "products", product.id, "Source product ID/SKU/unit preserved; packet count intentionally unset.")
                except IntegrityError as exc:
                    raise LegacyConversionError("Product ID or SKU conflicts with staged target data.") from exc

            address_rows = {int(e["row"]["id"]): e["row"] for e in rows.get("addresses", [])}
            stop_rows = {int(e["row"]["id"]): e["row"] for e in rows.get("plan_stops", [])}
            address_by_customer: dict[int, list[dict[str, Any]]] = {}
            for address in address_rows.values():
                address_by_customer.setdefault(int(address["customer_id"]), []).append(address)
            customers: dict[int, Customer] = {}
            for entry in rows.get("customers", []):
                r = entry["row"]
                choices = address_by_customer.get(int(r["id"]), [])
                selected_id = address_map.get(str(r["id"]))
                if selected_id is None and len(choices) == 1:
                    selected_id = int(choices[0]["id"])
                address = address_rows.get(selected_id) if selected_id is not None else None
                if address is None or int(address["customer_id"]) != int(r["id"]):
                    outcomes[("customers", entry["source_pk_json"])] = (
                        "blocked", None, None, "Customer requires an explicit valid address selection; coordinates are not present in legacy data.")
                    continue
                user_id = str(r["user_id"]) if r.get("user_id") is not None else None
                user = db.get(User, user_id) if user_id else None
                if user_id and (user is None or user.role != "customer"):
                    outcomes[("customers", entry["source_pk_json"])] = (
                        "blocked", None, None, "Linked account is absent or does not have the customer role.")
                    continue
                customer = Customer(id=str(r["id"]), user_id=user_id,
                    name=r["display_name"], phone=r.get("phone"), address=address["address_text"],
                    latitude=None, longitude=None,
                    delivery_instructions="\n".join(x for x in (address.get("landmark"), address.get("instructions")) if x) or None,
                    is_demo_data=False)
                db.add(customer); db.flush()
                customers[int(r["id"])] = customer
                converted("customers", entry, "customers", customer.id,
                    f"Source ID and selected address {selected_id} preserved; no coordinates inferred.")
                address_entry = next((x for x in rows.get("addresses", [])
                                      if int(x["row"]["id"]) == selected_id), None)
                if address_entry:
                    converted("addresses", address_entry, "customers", customer.id,
                              "Explicit address selected; text/instructions are represented where supported; unattended policy and other addresses remain in immutable archive.")

            # Rider profiles are safe only when linked to a preserved rider-role account.
            riders: dict[int, Rider] = {}
            for entry in rows.get("riders", []):
                r = entry["row"]
                user = db.get(User, str(r["user_id"])) if r.get("user_id") is not None else None
                if user is None or user.role != "rider":
                    outcomes[("riders", entry["source_pk_json"])] = (
                        "blocked", None, None, "Rider has no linked active legacy rider account.")
                    continue
                rider = Rider(id=str(r["id"]), user_id=user.id, availability="unknown",
                    capacity_config=json.dumps({"max_weight_grams": r["max_weight_grams"],
                                                "max_volume_ml": r["max_volume_ml"]}, separators=(",", ":")))
                db.add(rider); db.flush(); riders[int(r["id"])] = rider
                converted("riders", entry, "riders", rider.id, "Rider ID/account/capacity preserved; availability remains unknown.")

            # Customer/date duplicates and unresolved product/customer references block the order.
            order_entries = rows.get("orders", [])
            duplicate_keys: set[tuple[int, str]] = set()
            seen: set[tuple[int, str]] = set()
            for entry in order_entries:
                r = entry["row"]
                try:
                    key = int(r["customer_id"]), str(r["delivery_date"])
                except (TypeError, ValueError):
                    continue
                if key in seen:
                    duplicate_keys.add(key)
                seen.add(key)
            item_by_order: dict[int, list[dict[str, Any]]] = {}
            for item in rows.get("order_lines", []):
                item_by_order.setdefault(int(item["row"]["order_id"]), []).append(item)
            order_data: list[tuple[dict[str, Any], dict[str, Any], Customer, list[dict[str, Any]], str]] = []
            for entry in order_entries:
                r = entry["row"]
                try:
                    delivery_date = r["delivery_date"]
                    if isinstance(delivery_date, str):
                        delivery_date = date.fromisoformat(delivery_date)
                    key = int(r["customer_id"]), delivery_date.isoformat()
                    if key in duplicate_keys:
                        raise ValueError("multiple legacy orders share customer and service date")
                    if key[0] not in customers:
                        raise ValueError("customer profile was not converted")
                    if r["status"] not in ORDER_STATUS:
                        raise ValueError("legacy order status has no approved mapping")
                    line_entries = item_by_order.get(int(r["id"]), [])
                    if not line_entries:
                        raise ValueError("order has no order lines")
                    converted_lines = []
                    for line_entry in line_entries:
                        line = line_entry["row"]
                        product_id = line.get("product_id")
                        quantity = Decimal(str(line["quantity"]))
                        if product_id is None or int(product_id) not in products:
                            raise ValueError("order line product has no active product mapping")
                        if quantity <= 0 or quantity != quantity.to_integral_value():
                            raise ValueError("order quantity cannot be represented by current integer quantity field")
                        converted_lines.append((line_entry, line, products[int(product_id)], quantity))
                    existing = db.get(Order, str(r["id"]))
                    if existing is not None:
                        raise ValueError("target order ID already exists")
                    order_data.append((entry, r, customers[key[0]], converted_lines, delivery_date.isoformat()))
                except (ValueError, TypeError, InvalidOperation) as exc:
                    outcomes[("orders", entry["source_pk_json"])] = ("blocked", None, None, str(exc))

            # An existing customer/date order is a conflict, not something to merge.
            eligible = []
            for item in order_data:
                _, r, customer, _, day = item
                if db.scalar(select(Order.id).where(Order.customer_id == customer.id,
                                                     Order.delivery_date == day)):
                    outcomes[("orders", item[0]["source_pk_json"])] = (
                        "blocked", None, None, "Target already has an order for this customer/service date.")
                else:
                    eligible.append(item)

            by_date: dict[str, list[tuple[Any, ...]]] = {}
            for item in eligible:
                by_date.setdefault(item[4], []).append(item)
            batches: dict[str, OrderFinalizationBatch] = {}
            for day, date_orders in by_date.items():
                if db.scalar(select(OrderFinalizationBatch.id).where(OrderFinalizationBatch.service_date == date.fromisoformat(day))):
                    for item in date_orders:
                        outcomes[("orders", item[0]["source_pk_json"])] = (
                            "blocked", None, None, "Target already has a finalization for this service date; explicit correction is required.")
                    continue
                batch_id = _uuid(f"batch:{migration_id}:{day}")
                batch = OrderFinalizationBatch(id=batch_id, service_date=date.fromisoformat(day), revision_no=1,
                    source_system=f"legacy:{migration_id}", idempotency_key=f"legacy:{migration_id}:{day}",
                    status="finalized", created_by_user_id=None, finalized_at=datetime.now(timezone.utc))
                db.add(batch); db.flush(); batches[day] = batch

            imported_orders: dict[int, tuple[Order, DeliveryTask, DailyOrderSnapshot]] = {}
            for entry, r, customer, line_data, day in eligible:
                if day not in batches:
                    continue
                order_id = str(r["id"])
                addr = next((a["row"] for a in rows.get("addresses", []) if int(a["row"]["id"]) == int(r["address_id"])), None)
                address_snapshot = r.get("snapshot_address_text") or (addr or {}).get("address_text") or customer.address
                order = Order(id=order_id, customer_id=customer.id, status=ORDER_STATUS[r["status"]],
                    delivery_date=day, window_start=None, window_end=None,
                    address_snapshot=address_snapshot, is_demo_data=False,
                    created_at=r.get("created_at") or datetime.now(timezone.utc))
                db.add(order); db.flush()
                task = DeliveryTask(id=_uuid(f"task:{migration_id}:{order_id}"), order_id=order.id,
                    state={"delivered": "completed", "exception": "exception", "cancelled": "cancelled",
                           "out_for_delivery": "in_progress"}.get(order.status, "pending"))
                db.add(task)
                assignment = None
                snapshot_id = _uuid(f"snapshot:{migration_id}:{order_id}")
                snapshot = DailyOrderSnapshot(id=snapshot_id, order_id=order.id,
                    finalization_batch_id=batches[day].id, revision_no=1,
                    customer_snapshot_json=json.dumps({"name": customer.name, "address": address_snapshot,
                        "latitude": None, "longitude": None, "delivery_instructions": customer.delivery_instructions,
                        "delivery_window": {"start": None, "end": None}, "is_demo_data": False}, separators=(",", ":")),
                    route_snapshot_json=json.dumps({"route_id": None, "reason": "Legacy permanent route mapping unavailable"}, separators=(",", ":")),
                    distribution_requirements_json=json.dumps({"legacy_status": r["status"],
                        "legacy_source_order_id": r["id"], "assigned_warehouse_id": r.get("assigned_warehouse_id"),
                        "legacy_slot_id": r.get("slot_id"), "legacy_area_id": r.get("snapshot_area_id"),
                        "legacy_unattended_allowed": r.get("snapshot_unattended_allowed")}, separators=(",", ":")))
                db.add(snapshot); db.flush()
                for index, (line_entry, line, product, quantity) in enumerate(line_data, start=1):
                    db.add(OrderItem(id=str(line["id"]), order_id=order.id, product_id=product.id,
                        quantity=int(quantity), quantity_amount=quantity, daily_order_snapshot_id=snapshot.id,
                        line_number=index, product_name_snapshot=line.get("product_name_snapshot") or product.name,
                        quantity_unit_snapshot=line.get("unit_snapshot") or product.quantity_unit,
                        packet_count=None))
                    converted("order_lines", line_entry, "order_items", str(line["id"]),
                              "Order quantity and product snapshot preserved; packet count remains unknown.")
                imported_orders[int(r["id"])] = (order, task, snapshot)
                converted("orders", entry, "orders", order.id, "Stable order ID/status/address preserved; snapshot and stable task created without route/coordinates.")

            # Existing legacy rider events are actual history. Preserve the original plan/stop IDs in details;
            # the plan entities stay archived because they cannot be linked to permanent routes safely.
            for entry in rows.get("rider_stop_events", []):
                r = entry["row"]
                linked = imported_orders.get(int(r["order_id"]))
                actor_id = str(r["rider_user_id"]) if r.get("rider_user_id") is not None else None
                if linked is None or (actor_id and db.get(User, actor_id) is None):
                    outcomes[("rider_stop_events", entry["source_pk_json"])] = (
                        "blocked", None, None, "Event order or actor account was not converted; source event remains archived.")
                    continue
                outcome = str(r["outcome"])
                legacy_stop = stop_rows.get(int(r["stop_id"]), {})
                event = DeliveryEvent(id=str(r["id"]), order_id=linked[0].id,
                    delivery_task_id=linked[1].id, actor_user_id=actor_id,
                    event_type=EVENT_OUTCOME.get(outcome, f"legacy:{outcome}"),
                    source_system=f"legacy:{migration_id}", idempotency_key=f"legacy-event:{r['id']}",
                    details=json.dumps({"legacy_stop_id": r["stop_id"],
                        "legacy_plan_version_id": legacy_stop.get("plan_version_id"),
                        "legacy_route_id": legacy_stop.get("route_id"),
                        "legacy_order_id": r["order_id"], "legacy_outcome": outcome, "note": r.get("note")}, separators=(",", ":")),
                    occurred_at=r["occurred_at"], received_at=r.get("created_at") or datetime.now(timezone.utc))
                db.add(event); db.flush()
                if EVENT_OUTCOME.get(outcome) == "delivered":
                    linked[1].state = "completed"
                converted("rider_stop_events", entry, "delivery_events", event.id,
                          "Event timestamp/outcome/actor preserved; legacy stop and plan IDs retained in event details.")

            # Source rows without an active analogue are explicit blocked outcomes, never dropped.
            summary = {"conversion_run_id": run_id, "status": "completed", "converted": 0, "blocked": 0,
                       "by_source_table": {}, "active_tables": ["customers", "products", "riders", "orders", "order_items", "delivery_tasks", "daily_order_snapshots", "delivery_events"],
                       "limitations": ["No facilities, permanent routes, route polygons, delivery runs or plan stops converted without an approved facility/route crosswalk.",
                                       "No GPS or proof-of-delivery rows exist in the audited legacy schema.",
                                       "Subscriptions and packet manifests remain archived because weekly schedule and packet conversion are not representable without additional approved mappings."]}
            for (table, pk_json), (status, target_table, target_pk, reason) in outcomes.items():
                db.add(LegacyOperationalConversionRecord(id=_uuid(f"record:{run_id}:{table}:{pk_json}"),
                    conversion_run_id=run_id, source_table=table, source_pk_json=pk_json,
                    conversion_status=status, target_table=target_table, target_pk=target_pk, reason=reason))
                counts = summary["by_source_table"].setdefault(table, {"converted": 0, "blocked": 0})
                counts[status] += 1
                summary[status] += 1
            run.status = "completed"
            run.summary_json = json.dumps(summary, sort_keys=True, separators=(",", ":"))
            run.completed_at = datetime.now(timezone.utc)
            db.flush()
            return summary
    except LegacyConversionError:
        raise
    except IntegrityError as exc:
        raise LegacyConversionError("Target integrity/uniqueness rejected conversion; all conversion writes rolled back.") from exc
    except Exception as exc:
        logger.error("Operational conversion failed (%s); target transaction rolled back", type(exc).__name__)
        raise LegacyConversionError(f"Operational conversion failed ({type(exc).__name__}); transaction rolled back.") from exc


def main() -> int:
    import argparse
    from sqlalchemy import create_engine

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--migration-id", required=True)
    parser.add_argument("--confirm-target-database", required=True)
    parser.add_argument("--mapping-json", type=Path, help="Optional reviewed JSON file for customer_address_ids")
    args = parser.parse_args()
    target_url = os.getenv("MIGRATION_TARGET_DATABASE_URL")
    if not target_url:
        parser.error("Set MIGRATION_TARGET_DATABASE_URL; connection values are not printed.")
    target_name = make_url(target_url).database or ""
    if target_name != args.confirm_target_database:
        parser.error("Target database name confirmation does not match.")
    if not (target_name.endswith("_migration_test") or target_name.endswith("_migration_stage")):
        parser.error("Operational conversion is restricted to *_migration_test or *_migration_stage targets.")
    try:
        mapping = json.loads(args.mapping_json.read_text()) if args.mapping_json else {}
        if not isinstance(mapping, dict):
            parser.error("Mapping JSON must contain an object.")
        engine = create_engine(target_url, pool_pre_ping=True)
        try:
            result = convert_archived_operational_data(engine, args.migration_id, mapping)
        finally:
            engine.dispose()
    except (OSError, json.JSONDecodeError, LegacyConversionError, ValueError) as exc:
        logger.error("Conversion refused/failed: %s", str(exc))
        return 1
    except Exception as exc:
        logger.error("Conversion failed (%s); connection details withheld.", type(exc).__name__)
        return 1
    logger.info("Conversion result: %s", json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    raise SystemExit(main())

