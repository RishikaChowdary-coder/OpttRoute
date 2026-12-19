"""Dispatcher-reviewed rider absence recovery proposals."""
from datetime import datetime, timezone
import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.dependencies import require_roles
from app.models import (
    AuditEvent, DailyOrderSnapshot, DailyPlanHead, DeliveryEvent, DeliveryPlanActivationEvent,
    DeliveryPlanStop, DeliveryPlanVersion, DeliveryRecoveryAllocation, DeliveryRecoveryAlternative,
    DeliveryRecoveryDecision, DeliveryRecoveryProposal, DeliveryRun, DeliveryTask, DistributionFacility,
    GPSPosition, OperationalSetting, Order, OrderItem, PlanRiderAssignment, Rider, User, UserRole,
)
from app.operational_schemas import RecoveryDecisionInput, RiderAbsenceRequest
from app.routing import OSRMRoadDistanceProvider, RoutingProviderUnavailable, optimize_single_vehicle
from app.realtime import manager

router = APIRouter(prefix="/api/v1", tags=["recovery"])
MANAGERS = (UserRole.DISPATCHER, UserRole.HUB_INSPECTOR)


def _packet_count(db: Session, task_id: str, batch_id: str) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(OrderItem.packet_count), 0)).join(
        DailyOrderSnapshot, DailyOrderSnapshot.id == OrderItem.daily_order_snapshot_id).join(
        DeliveryTask, DeliveryTask.order_id == DailyOrderSnapshot.order_id).where(
        DeliveryTask.id == task_id, DailyOrderSnapshot.finalization_batch_id == batch_id)) or 0)


def _snapshot_stop(db: Session, stop: DeliveryPlanStop, batch_id: str) -> dict[str, Any]:
    snapshot = db.scalar(select(DailyOrderSnapshot).join(DeliveryTask,
        DeliveryTask.order_id == DailyOrderSnapshot.order_id).where(
        DeliveryTask.id == stop.delivery_task_id,
        DailyOrderSnapshot.finalization_batch_id == batch_id))
    if snapshot is None:
        raise HTTPException(status_code=409, detail="A task is missing its immutable finalized snapshot")
    customer = json.loads(snapshot.customer_snapshot_json)
    if customer.get("latitude") is None or customer.get("longitude") is None:
        raise HTTPException(status_code=422, detail=f"Delivery task {stop.delivery_task_id} has no verified coordinates")
    return {"task_id": stop.delivery_task_id, "snapshot": json.loads(stop.plan_snapshot_json),
        "latitude": float(customer["latitude"]), "longitude": float(customer["longitude"]),
        "packet_count": _packet_count(db, stop.delivery_task_id, batch_id)}


def _rider_capacity(rider: Rider, default_capacity: int) -> int:
    try:
        return int(json.loads(rider.capacity_config).get("packet_capacity", default_capacity))
    except (ValueError, TypeError, AttributeError):
        return default_capacity


def _baseline_metrics(plan: DeliveryPlanVersion, run_id: str) -> tuple[int, int]:
    try:
        metrics = json.loads(plan.evaluation_snapshot_json).get("routes", [])
        route = next((row for row in metrics if row["delivery_run_id"] == run_id), {})
        return int(route.get("road_distance_meters", 0)), int(route.get("travel_time_seconds", 0))
    except (ValueError, TypeError, KeyError):
        return 0, 0


@router.post("/delivery-runs/{run_id}/recovery-proposals", status_code=201)
async def propose_rider_absence_recovery(run_id: str, payload: RiderAbsenceRequest, db: Session = Depends(get_db),
                                   actor: User = Depends(require_roles(*MANAGERS))):
    replay = db.scalar(select(DeliveryRecoveryProposal).where(
        DeliveryRecoveryProposal.source_system == payload.source_system,
        DeliveryRecoveryProposal.idempotency_key == payload.idempotency_key))
    if replay:
        if replay.delivery_run_id != run_id:
            raise HTTPException(status_code=409, detail="Recovery proposal idempotency key was already used for another run")
        return _proposal_response(db, replay, idempotent_replay=True)
    run = db.get(DeliveryRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Delivery run not found")
    head = db.get(DailyPlanHead, {"distribution_centre_id": run.distribution_centre_id, "service_date": run.service_date})
    plan = db.get(DeliveryPlanVersion, head.active_plan_version_id) if head and head.active_plan_version_id else None
    if plan is None or plan.status != "approved":
        raise HTTPException(status_code=409, detail="The run has no active approved plan")
    assignment = db.scalar(select(PlanRiderAssignment).where(
        PlanRiderAssignment.plan_version_id == plan.id,
        PlanRiderAssignment.delivery_run_id == run.id))
    if assignment is None:
        raise HTTPException(status_code=409, detail="The run has no rider assignment to recover")
    absent_rider = db.get(Rider, assignment.rider_id)
    all_stops = db.scalars(select(DeliveryPlanStop).where(
        DeliveryPlanStop.plan_version_id == plan.id,
        DeliveryPlanStop.delivery_run_id == run.id).order_by(DeliveryPlanStop.sequence_no)).all()
    pending_stops = [stop for stop in all_stops if (db.get(DeliveryTask, stop.delivery_task_id).state not in {"completed", "cancelled"})]
    if not pending_stops:
        raise HTTPException(status_code=409, detail="The run has no remaining deliveries to recover")
    pending_info = [_snapshot_stop(db, stop, plan.finalization_batch_id) for stop in pending_stops]
    packet_total = sum(row["packet_count"] for row in pending_info)
    proposed = DeliveryRecoveryProposal(delivery_run_id=run.id, active_plan_version_id=plan.id,
        absent_rider_id=absent_rider.id, source_system=payload.source_system,
        idempotency_key=payload.idempotency_key, absence_reason=payload.absence_reason,
        proposed_by_user_id=actor.id, status="pending_review")
    db.add(proposed)
    absent_rider.availability = "unavailable"
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail="A recovery proposal is already pending for this run") from exc

    capacity_setting = db.scalar(select(OperationalSetting).where(OperationalSetting.key == "optimization_constraints"))
    default_capacity = int(json.loads(capacity_setting.value_json).get("packet_capacity", 100)) if capacity_setting else 100
    assigned_ids = set(db.scalars(select(PlanRiderAssignment.rider_id).join(
        DeliveryPlanVersion, DeliveryPlanVersion.id == PlanRiderAssignment.plan_version_id).where(
        DeliveryPlanVersion.distribution_centre_id == run.distribution_centre_id,
        DeliveryPlanVersion.service_date == run.service_date,
        DeliveryPlanVersion.status == "approved")))
    backups = db.scalars(select(Rider).where(Rider.availability == "available", Rider.id != absent_rider.id)).all()
    unassigned_backups = [rider for rider in backups if rider.id not in assigned_ids]
    feasible_backups = [rider for rider in unassigned_backups if _rider_capacity(rider, default_capacity) >= packet_total]
    alternatives: list[DeliveryRecoveryAlternative] = []

    if feasible_backups:
        backup = max(feasible_backups, key=lambda rider: _rider_capacity(rider, default_capacity))
        baseline_distance, baseline_duration = _baseline_metrics(plan, run.id)
        option = DeliveryRecoveryAlternative(proposal_id=proposed.id, option_no=1,
            strategy="backup_rider", rider_id=backup.id, feasible=True,
            added_distance_meters=0, packet_count=packet_total,
            capacity_after_assignment=_rider_capacity(backup, default_capacity) - packet_total,
            estimated_completion_seconds=baseline_duration,
            details_json=json.dumps({"route_orders": {run.id: [row["task_id"] for row in pending_info]},
                "target_riders": {run.id: backup.id}, "baseline_distance_meters": baseline_distance,
                "route_metrics": {run.id: {"road_distance_meters": baseline_distance,
                    "baseline_distance_meters": baseline_distance,
                    "travel_time_seconds": baseline_duration, "packet_count": packet_total,
                    "capacity": _rider_capacity(backup, default_capacity),
                    "capacity_after_assignment": _rider_capacity(backup, default_capacity) - packet_total}},
                "evaluation_source": "active plan road metrics"}, separators=(",", ":")))
        db.add(option)
        db.flush()
        for sequence, row in enumerate(pending_info, 1):
            db.add(DeliveryRecoveryAllocation(alternative_id=option.id, delivery_task_id=row["task_id"],
                target_delivery_run_id=run.id, sequence_no=sequence))
        alternatives.append(option)
    else:
        if not unassigned_backups:
            # Only explicitly available, already assigned riders on nearby active runs are split candidates.
            pass
        target_rows = db.execute(select(DeliveryRun, PlanRiderAssignment, Rider).join(
            PlanRiderAssignment, PlanRiderAssignment.delivery_run_id == DeliveryRun.id).join(
            DeliveryPlanVersion, DeliveryPlanVersion.id == PlanRiderAssignment.plan_version_id).join(
            Rider, Rider.id == PlanRiderAssignment.rider_id).where(
            DeliveryPlanVersion.id == plan.id,
            DeliveryRun.id != run.id,
            Rider.availability == "available")).all()
        target_rows.sort(key=lambda row: row[0].id)
        target_loads: dict[str, dict[str, Any]] = {}
        for target_run, target_assignment, target_rider in target_rows:
            target_stops = db.scalars(select(DeliveryPlanStop).where(
                DeliveryPlanStop.plan_version_id == plan.id,
                DeliveryPlanStop.delivery_run_id == target_run.id).order_by(DeliveryPlanStop.sequence_no)).all()
            active_info = []
            for stop in target_stops:
                task = db.get(DeliveryTask, stop.delivery_task_id)
                if task and task.state not in {"completed", "cancelled"}:
                    active_info.append(_snapshot_stop(db, stop, plan.finalization_batch_id))
            max_capacity = _rider_capacity(target_rider, default_capacity)
            load = sum(row["packet_count"] for row in active_info)
            target_loads[target_run.id] = {"run": target_run, "assignment": target_assignment,
                "rider": target_rider, "stops": target_stops, "active_info": active_info,
                "capacity": max_capacity, "free": max(0, max_capacity - load)}
        allocations: dict[str, list[dict[str, Any]]] = {target_id: [] for target_id in target_loads}
        left = list(pending_info)
        for target_id, target in target_loads.items():
            available_packets = target["free"]
            selected, remaining = [], []
            for item in left:
                if item["packet_count"] <= available_packets:
                    selected.append(item)
                    available_packets -= item["packet_count"]
                else:
                    remaining.append(item)
            allocations[target_id] = selected
            left = remaining
            if not left:
                break
        allocation_options: list[dict[str, list[dict[str, Any]]]] = []
        if not left and any(allocations.values()):
            allocation_options.append(allocations)
        for target_id, target in target_loads.items():
            if target["free"] >= packet_total:
                alternative_allocation = {key: [] for key in target_loads}
                alternative_allocation[target_id] = list(pending_info)
                allocation_options.append(alternative_allocation)
        unique_options = []
        signatures = set()
        for allocation_option in allocation_options:
            signature = tuple((key, tuple(item["task_id"] for item in value))
                              for key, value in allocation_option.items() if value)
            if signature and signature not in signatures:
                signatures.add(signature)
                unique_options.append(allocation_option)
        if unique_options:
            settings = get_settings()
            if not settings.road_routing_base_url:
                db.rollback()
                raise HTTPException(status_code=503, detail="Configure road routing before comparing route-split recovery")
            provider = OSRMRoadDistanceProvider(settings.road_routing_base_url)
            for option_no, allocation_option in enumerate(unique_options, start=1):
                route_orders: dict[str, list[str]] = {}
                route_metrics: dict[str, dict[str, int]] = {}
                added_distance, completion = 0, 0
                try:
                    for target_id, extra_info in allocation_option.items():
                        if not extra_info:
                            continue
                        target = target_loads[target_id]
                        points = target["active_info"] + extra_info
                        dark_store = db.get(DistributionFacility, target["run"].route.dark_store_id)
                        depot_setting = db.scalar(select(OperationalSetting.value_json).where(
                            OperationalSetting.key == f"facility_coordinates:{dark_store.id}"))
                        if depot_setting is None:
                            raise HTTPException(status_code=422, detail="Nearby dark store has no configured coordinates")
                        depot = json.loads(depot_setting)
                        locations = [(float(depot["longitude"]), float(depot["latitude"]))] + [
                            (row["longitude"], row["latitude"]) for row in points]
                        distances, durations = provider.matrix(locations)
                        sequence = optimize_single_vehicle(distances, durations,
                            [row["packet_count"] for row in points], target["capacity"])
                        route_orders[target_id] = [points[index]["task_id"] for index in sequence]
                        route_distance = sum(distances[a][b] for a, b in zip([0] + [i + 1 for i in sequence],
                            [i + 1 for i in sequence] + [0]))
                        route_duration = sum(durations[a][b] for a, b in zip([0] + [i + 1 for i in sequence],
                            [i + 1 for i in sequence] + [0]))
                        baseline_distance, _ = _baseline_metrics(plan, target_id)
                        added_distance += max(0, route_distance - baseline_distance)
                        completion = max(completion, route_duration)
                        route_metrics[target_id] = {"road_distance_meters": route_distance,
                            "baseline_distance_meters": baseline_distance, "travel_time_seconds": route_duration,
                            "packet_count": sum(row["packet_count"] for row in points),
                            "capacity": target["capacity"], "capacity_after_assignment": target["capacity"] - sum(row["packet_count"] for row in points)}
                except RoutingProviderUnavailable as exc:
                    db.rollback()
                    raise HTTPException(status_code=503, detail=str(exc)) from exc
                except ValueError:
                    continue
                option = DeliveryRecoveryAlternative(proposal_id=proposed.id, option_no=option_no,
                    strategy="route_split", rider_id=None, target_delivery_run_id=None, feasible=True,
                    added_distance_meters=added_distance, packet_count=packet_total,
                    capacity_after_assignment=None, estimated_completion_seconds=completion,
                    details_json=json.dumps({"route_orders": route_orders, "route_metrics": route_metrics,
                        "target_riders": {key: target_loads[key]["rider"].id for key in route_orders}}, separators=(",", ":")))
                db.add(option)
                db.flush()
                for target_id, task_order in route_orders.items():
                    recovery_task_ids = {row["task_id"] for row in allocation_option[target_id]}
                    for sequence, task_id in enumerate(task_order, 1):
                        if task_id in recovery_task_ids:
                            db.add(DeliveryRecoveryAllocation(alternative_id=option.id, delivery_task_id=task_id,
                                target_delivery_run_id=target_id, sequence_no=sequence))
                alternatives.append(option)
        if not any(alt.strategy == "route_split" and alt.feasible for alt in alternatives):
            infeasible = DeliveryRecoveryAlternative(proposal_id=proposed.id,
                option_no=len(alternatives) + 1, strategy="route_split", feasible=False,
                added_distance_meters=0, packet_count=packet_total, estimated_completion_seconds=0,
                details_json=json.dumps({"reason": "No available nearby routes have sufficient configured capacity"}))
            db.add(infeasible)
            alternatives.append(infeasible)
        else:
            infeasible = DeliveryRecoveryAlternative(proposal_id=proposed.id, option_no=1,
                strategy="route_split", feasible=False, added_distance_meters=0, packet_count=packet_total,
                estimated_completion_seconds=0,
                details_json=json.dumps({"reason": "No available nearby routes have sufficient configured capacity"}))
            db.add(infeasible)
            alternatives.append(infeasible)

    db.add(AuditEvent(actor_user_id=actor.id, action="delivery_recovery.proposed",
        entity_type="delivery_recovery_proposal", entity_id=proposed.id,
        details=json.dumps({"alternative_count": len(alternatives)})))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        prior = db.scalar(select(DeliveryRecoveryProposal).where(
            DeliveryRecoveryProposal.source_system == payload.source_system,
            DeliveryRecoveryProposal.idempotency_key == payload.idempotency_key))
        if prior:
            return _proposal_response(db, prior, idempotent_replay=True)
        raise HTTPException(status_code=409, detail="A recovery proposal conflicts with an existing proposal") from exc
    result = _proposal_response(db, proposed, idempotent_replay=False)
    await manager.publish("recovery.proposed", {"proposal_id": proposed.id,
        "delivery_run_id": run.id, "status": proposed.status,
        "alternatives": result["alternatives"]}, delivery_run_ids={run.id}, rider_ids={absent_rider.id})
    return result


def _proposal_response(db: Session, proposal: DeliveryRecoveryProposal, idempotent_replay: bool):
    return {"id": proposal.id, "delivery_run_id": proposal.delivery_run_id,
        "active_plan_version_id": proposal.active_plan_version_id, "absent_rider_id": proposal.absent_rider_id,
        "status": proposal.status, "idempotent_replay": idempotent_replay,
        "alternatives": [{"id": alternative.id, "strategy": alternative.strategy,
            "rider_id": alternative.rider_id, "target_delivery_run_id": alternative.target_delivery_run_id,
            "feasible": alternative.feasible, "added_distance_meters": alternative.added_distance_meters,
            "packet_count": alternative.packet_count,
            "capacity_after_assignment": alternative.capacity_after_assignment,
            "estimated_completion_seconds": alternative.estimated_completion_seconds,
            "details": json.loads(alternative.details_json)} for alternative in proposal.alternatives]}


@router.get("/recovery-proposals")
def list_recovery_proposals(status: str | None = None, db: Session = Depends(get_db),
                            _actor: User = Depends(require_roles(*MANAGERS))):
    query = select(DeliveryRecoveryProposal).order_by(DeliveryRecoveryProposal.created_at.desc())
    if status:
        query = query.where(DeliveryRecoveryProposal.status == status)
    return [_proposal_response(db, row, idempotent_replay=False) for row in db.scalars(query.limit(200)).all()]


@router.post("/recovery-proposals/{proposal_id}/decision")
async def decide_recovery(proposal_id: str, payload: RecoveryDecisionInput, db: Session = Depends(get_db),
                    actor: User = Depends(require_roles(UserRole.DISPATCHER))):
    prior_decision = db.scalar(select(DeliveryRecoveryDecision).where(
        DeliveryRecoveryDecision.source_system == "dispatcher-api",
        DeliveryRecoveryDecision.idempotency_key == payload.idempotency_key))
    if prior_decision:
        if prior_decision.proposal_id != proposal_id:
            raise HTTPException(status_code=409, detail="Recovery decision idempotency key was already used for another proposal")
        return {"proposal_id": prior_decision.proposal_id, "decision": prior_decision.decision,
                "idempotent_replay": True}
    proposal = db.get(DeliveryRecoveryProposal, proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail="Recovery proposal not found")
    if proposal.status != "pending_review":
        if proposal.status in {"approved", "committed", "rejected"}:
            return {"proposal_id": proposal.id, "decision": proposal.status, "idempotent_replay": True,
                    "resulting_plan_version_id": proposal.resulting_plan_version_id}
        raise HTTPException(status_code=409, detail="Recovery proposal is no longer reviewable")
    alternative = None
    if payload.decision == "approved":
        alternative = db.get(DeliveryRecoveryAlternative, payload.alternative_id) if payload.alternative_id else None
        if alternative is None or alternative.proposal_id != proposal.id or not alternative.feasible:
            raise HTTPException(status_code=422, detail="Choose a feasible alternative from this proposal")
    plan = db.get(DeliveryPlanVersion, proposal.active_plan_version_id)
    if plan is None:
        raise HTTPException(status_code=409, detail="Active plan history is unavailable")
    decision = DeliveryRecoveryDecision(proposal_id=proposal.id,
        alternative_id=alternative.id if alternative else None, decision=payload.decision,
        reviewed_by_user_id=actor.id, source_system="dispatcher-api",
        idempotency_key=payload.idempotency_key, reason=payload.reason)
    db.add(decision)
    proposal.status = payload.decision
    proposal.reviewed_at = datetime.now(timezone.utc)
    if payload.decision == "rejected":
        db.add(AuditEvent(actor_user_id=actor.id, action="delivery_recovery.rejected",
            entity_type="delivery_recovery_proposal", entity_id=proposal.id,
            details=json.dumps({"reason": payload.reason})))
        db.commit()
        await manager.publish("recovery.rejected", {"proposal_id": proposal.id,
            "status": "rejected", "reason": payload.reason}, delivery_run_ids={proposal.delivery_run_id})
        return {"proposal_id": proposal.id, "decision": "rejected", "idempotent_replay": False}

    run = db.get(DeliveryRun, proposal.delivery_run_id)
    head = db.get(DailyPlanHead, {"distribution_centre_id": plan.distribution_centre_id, "service_date": plan.service_date})
    if head is None or head.active_plan_version_id != plan.id:
        raise HTTPException(status_code=409, detail="Plan changed while recovery was under review; create a new proposal")
    next_version = (db.scalar(select(func.max(DeliveryPlanVersion.version_no)).where(
        DeliveryPlanVersion.distribution_centre_id == plan.distribution_centre_id,
        DeliveryPlanVersion.service_date == plan.service_date)) or plan.version_no) + 1
    recovery_details = json.loads(alternative.details_json)
    evaluation = json.loads(plan.evaluation_snapshot_json or "{}")
    route_metric_updates = recovery_details.get("route_metrics", {})
    if route_metric_updates:
        current_routes = {row.get("delivery_run_id"): row for row in evaluation.get("routes", [])}
        for affected_run_id, metric_values in route_metric_updates.items():
            current_routes[affected_run_id] = {**current_routes.get(affected_run_id, {}),
                "delivery_run_id": affected_run_id, **metric_values}
        evaluation["routes"] = list(current_routes.values())
    evaluation["recovery_proposal_id"] = proposal.id
    evaluation["recovery_alternative_id"] = alternative.id
    new_plan = DeliveryPlanVersion(distribution_centre_id=plan.distribution_centre_id,
        service_date=plan.service_date, finalization_batch_id=plan.finalization_batch_id,
        version_no=next_version, status="approved", constraints_snapshot_json=plan.constraints_snapshot_json,
        evaluation_snapshot_json=json.dumps(evaluation, separators=(",", ":")), created_by_user_id=actor.id)
    db.add(new_plan)
    db.flush()
    allocations = db.scalars(select(DeliveryRecoveryAllocation).where(
        DeliveryRecoveryAllocation.alternative_id == alternative.id)).all()
    moved = {row.delivery_task_id: row for row in allocations}
    route_orders = json.loads(alternative.details_json).get("route_orders", {})
    rows = db.scalars(select(DeliveryPlanStop).where(DeliveryPlanStop.plan_version_id == plan.id)
                      .order_by(DeliveryPlanStop.delivery_run_id, DeliveryPlanStop.sequence_no)).all()
    pending_by_run: dict[str, list[DeliveryPlanStop]] = {}
    for stop in rows:
        task = db.get(DeliveryTask, stop.delivery_task_id)
        if task is None or task.state in {"completed", "cancelled"} or task.id in moved:
            continue
        pending_by_run.setdefault(stop.delivery_run_id, []).append(stop)
    target_runs = {row.target_delivery_run_id for row in allocations}
    for route_run_id in target_runs:
        order_ids = route_orders.get(route_run_id)
        if order_ids:
            stop_by_task = {stop.delivery_task_id: stop for stop in rows if stop.delivery_run_id == route_run_id}
            for allocation in allocations:
                if allocation.target_delivery_run_id == route_run_id:
                    stop_by_task[allocation.delivery_task_id] = next((stop for stop in rows if stop.delivery_task_id == allocation.delivery_task_id), None)
            for sequence, task_id in enumerate(order_ids, 1):
                task = db.get(DeliveryTask, task_id)
                if task is None or task.state in {"completed", "cancelled"}:
                    continue
                if task_id in moved:
                    old_stop = next(stop for stop in rows if stop.delivery_task_id == task_id)
                    db.add(DeliveryPlanStop(plan_version_id=new_plan.id, delivery_task_id=task_id,
                        delivery_run_id=route_run_id, sequence_no=sequence, plan_snapshot_json=old_stop.plan_snapshot_json))
                elif task_id in stop_by_task:
                    old_stop = stop_by_task[task_id]
                    db.add(DeliveryPlanStop(plan_version_id=new_plan.id, delivery_task_id=task_id,
                        delivery_run_id=route_run_id, sequence_no=sequence, plan_snapshot_json=old_stop.plan_snapshot_json))
    # Preserve all still-open deliveries from unaffected runs in their existing sequence.
    for existing_run, stops in pending_by_run.items():
        if existing_run in target_runs:
            continue
        for sequence, old_stop in enumerate(stops, 1):
            db.add(DeliveryPlanStop(plan_version_id=new_plan.id, delivery_task_id=old_stop.delivery_task_id,
                delivery_run_id=existing_run, sequence_no=sequence, plan_snapshot_json=old_stop.plan_snapshot_json))
    assignments = db.scalars(select(PlanRiderAssignment).where(PlanRiderAssignment.plan_version_id == plan.id)).all()
    target_riders = json.loads(alternative.details_json).get("target_riders", {})
    for old in assignments:
        if old.delivery_run_id == proposal.delivery_run_id:
            continue
        db.add(PlanRiderAssignment(plan_version_id=new_plan.id, delivery_run_id=old.delivery_run_id,
            rider_id=old.rider_id, vehicle_id=old.vehicle_id, source_system="recovery",
            idempotency_key=f"{proposal.id}:{old.delivery_run_id}", assigned_by_user_id=actor.id,
            assignment_reason="Preserved during approved rider absence recovery"))
    for target_run_id, target_rider_id in target_riders.items():
        if db.scalar(select(PlanRiderAssignment.id).where(
            PlanRiderAssignment.plan_version_id == new_plan.id,
            PlanRiderAssignment.delivery_run_id == target_run_id)) is None:
            db.add(PlanRiderAssignment(plan_version_id=new_plan.id, delivery_run_id=target_run_id,
                rider_id=target_rider_id, source_system="recovery",
                idempotency_key=f"{proposal.id}:{target_run_id}", assigned_by_user_id=actor.id,
                assignment_reason=f"Approved recovery for run {run.id}"))
    plan.status = "superseded"
    head.active_plan_version_id = new_plan.id
    head.updated_at = datetime.now(timezone.utc)
    proposal.status = "committed"
    proposal.selected_alternative_id = alternative.id
    proposal.resulting_plan_version_id = new_plan.id
    db.add(DeliveryPlanActivationEvent(plan_version_id=plan.id, action="superseded",
        source_system="recovery", idempotency_key=f"{payload.idempotency_key}:old", actor_user_id=actor.id))
    db.add(DeliveryPlanActivationEvent(plan_version_id=new_plan.id, action="activated",
        source_system="recovery", idempotency_key=f"{payload.idempotency_key}:new", actor_user_id=actor.id))
    db.add(AuditEvent(actor_user_id=actor.id, action="delivery_recovery.committed",
        entity_type="delivery_recovery_proposal", entity_id=proposal.id,
        details=json.dumps({"alternative_id": alternative.id, "plan_version_id": new_plan.id,
            "reason": payload.reason})))
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        prior = db.scalar(select(DeliveryRecoveryDecision).where(
            DeliveryRecoveryDecision.source_system == "dispatcher-api",
            DeliveryRecoveryDecision.idempotency_key == payload.idempotency_key))
        if prior:
            return {"proposal_id": prior.proposal_id, "decision": prior.decision,
                    "resulting_plan_version_id": proposal.resulting_plan_version_id, "idempotent_replay": True}
        raise HTTPException(status_code=409, detail="Recovery approval conflicts with a concurrent plan change") from exc
    run_ids = set(db.scalars(select(DeliveryPlanStop.delivery_run_id).where(DeliveryPlanStop.plan_version_id == new_plan.id)))
    rider_ids = set(db.scalars(select(PlanRiderAssignment.rider_id).where(PlanRiderAssignment.plan_version_id == new_plan.id)))
    order_ids = set(db.scalars(select(DeliveryTask.order_id).join(DeliveryPlanStop,
        DeliveryPlanStop.delivery_task_id == DeliveryTask.id).where(DeliveryPlanStop.plan_version_id == new_plan.id)))
    await manager.publish("plan.recovered", {"proposal_id": proposal.id,
        "plan_version_id": new_plan.id, "version_no": new_plan.version_no,
        "delivery_run_ids": list(run_ids), "order_ids": list(order_ids)},
        rider_ids=rider_ids, delivery_run_ids=run_ids, order_ids=order_ids)
    return {"proposal_id": proposal.id, "decision": "committed", "resulting_plan_version_id": new_plan.id,
            "idempotent_replay": False}
