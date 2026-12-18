"""Constrained multi-depot routing for a single delivery date."""
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from ortools.constraint_solver import pywrapcp, routing_enums_pb2

from app.config import settings
from app.travel import TravelMatrix, TravelMatrixProvider

UNASSIGNED_PENALTY = 1_000_000_000


@dataclass(frozen=True)
class ProductDemand:
    product_id: int
    quantity: int
    weight_grams_each: int
    volume_ml_each: int


@dataclass(frozen=True)
class OrderDemand:
    order_id: int
    slot_id: int
    area_id: int
    fixed_warehouse_id: int | None
    products: tuple[ProductDemand, ...]

    @property
    def weight_grams(self) -> int:
        return sum(p.quantity * p.weight_grams_each for p in self.products)

    @property
    def volume_ml(self) -> int:
        return sum(p.quantity * p.volume_ml_each for p in self.products)

    @property
    def product_quantities(self) -> dict[int, int]:
        result: dict[int, int] = {}
        for product in self.products:
            result[product.product_id] = result.get(product.product_id, 0) + product.quantity
        return result


@dataclass(frozen=True)
class RiderOption:
    rider_id: int
    max_weight_grams: int
    max_volume_ml: int


@dataclass(frozen=True)
class WarehouseOption:
    warehouse_id: int
    area_ids: frozenset[int]
    loading_capacity_orders: int | None


@dataclass(frozen=True)
class SlotOption:
    slot_id: int
    name: str
    start_minute: int
    end_minute: int


@dataclass(frozen=True)
class RouteStopResult:
    order_id: int
    sequence: int
    arrival_minute: int
    travel_from_previous_minutes: int
    distance_from_previous_units: int


@dataclass(frozen=True)
class RouteResult:
    warehouse_id: int
    rider_id: int
    slot_id: int
    departure_minute: int
    return_minute: int
    total_distance_units: int
    stop_count: int
    total_weight_grams: int
    total_volume_ml: int
    stops: tuple[RouteStopResult, ...]


def _order_diagnostic(order: OrderDemand, warehouses: list[WarehouseOption], riders: list[RiderOption],
                      stock: dict[tuple[int, int], int], available_rider_ids: set[int]) -> tuple[str, str, dict[str, Any]] | None:
    covering = [w for w in warehouses if order.area_id in w.area_ids]
    if order.fixed_warehouse_id is not None:
        covering = [w for w in covering if w.warehouse_id == order.fixed_warehouse_id]
    if not covering:
        return ("NO_WAREHOUSE_COVERAGE", "No active warehouse serving this delivery area is eligible.",
                {"area_id": order.area_id, "fixed_warehouse_id": order.fixed_warehouse_id})
    in_stock = [w for w in covering if all(
        stock.get((w.warehouse_id, product_id), 0) >= quantity
        for product_id, quantity in order.product_quantities.items())]
    if not in_stock:
        return ("INSUFFICIENT_INVENTORY", "No serving warehouse has enough available stock for every order line.",
                {"warehouse_ids_checked": [w.warehouse_id for w in covering],
                 "required_quantities": order.product_quantities})
    slot_riders = [r for r in riders if r.rider_id in available_rider_ids]
    if not slot_riders:
        return ("NO_RIDER_AVAILABLE", "No active rider registered as available for this delivery slot.",
                {"slot_rider_count": 0})
    capable = [r for r in slot_riders if order.weight_grams <= r.max_weight_grams
               and order.volume_ml <= r.max_volume_ml]
    if not capable:
        return ("RIDER_CAPACITY", "No available rider can carry this order's weight and volume.",
                {"weight_grams": order.weight_grams, "volume_ml": order.volume_ml,
                 "available_rider_ids": [r.rider_id for r in slot_riders]})
    return None


def optimize_slot(*, delivery_date: date, slot: SlotOption, orders: list[OrderDemand],
                  warehouses: list[WarehouseOption], riders: list[RiderOption],
                  available_rider_ids: set[int], rider_ready_minute: dict[int, int],
                  stock_limits: dict[tuple[int, int], int], provider: TravelMatrixProvider,
                  time_limit_seconds: int | None = None) -> tuple[list[RouteResult], dict[int, tuple[str, str, dict[str, Any]]]]:
    """Solve one slot across multiple warehouses with rider and shared stock constraints."""
    diagnostics: dict[int, tuple[str, str, dict[str, Any]]] = {}
    candidates: list[OrderDemand] = []
    allowed_warehouse_ids: dict[int, set[int]] = {}
    for order in sorted(orders, key=lambda item: item.order_id):
        reason = _order_diagnostic(order, warehouses, riders, stock_limits, available_rider_ids)
        if reason:
            diagnostics[order.order_id] = reason
            continue
        eligible_warehouses = {w.warehouse_id for w in warehouses
                               if order.area_id in w.area_ids
                               and (order.fixed_warehouse_id is None or w.warehouse_id == order.fixed_warehouse_id)
                               and all(stock_limits.get((w.warehouse_id, p), 0) >= q
                                       for p, q in order.product_quantities.items())}
        allowed_warehouse_ids[order.order_id] = eligible_warehouses
        candidates.append(order)
    if not candidates:
        return [], diagnostics

    candidate_warehouses = [w for w in warehouses if any(w.warehouse_id in allowed_warehouse_ids[o.order_id]
                                                         for o in candidates)]
    candidate_riders = [r for r in riders if r.rider_id in available_rider_ids
                        and rider_ready_minute.get(r.rider_id, slot.start_minute) < slot.end_minute]
    vehicles: list[tuple[RiderOption, WarehouseOption]] = []
    for rider in candidate_riders:
        for warehouse in candidate_warehouses:
            if any(warehouse.warehouse_id in allowed_warehouse_ids[o.order_id]
                   and o.weight_grams <= rider.max_weight_grams and o.volume_ml <= rider.max_volume_ml
                   for o in candidates):
                vehicles.append((rider, warehouse))
    if not vehicles:
        for order in candidates:
            diagnostics[order.order_id] = (
                "NO_FEASIBLE_RIDER_WAREHOUSE_PAIR",
                "No available rider and serving warehouse combination can carry this order.",
                {"weight_grams": order.weight_grams, "volume_ml": order.volume_ml},
            )
        return [], diagnostics

    eligible_vehicle_by_order: dict[int, list[int]] = {}
    feasible_candidates: list[OrderDemand] = []
    for order in candidates:
        allowed = [vehicle_index for vehicle_index, (rider, warehouse) in enumerate(vehicles)
                   if warehouse.warehouse_id in allowed_warehouse_ids[order.order_id]
                   and order.weight_grams <= rider.max_weight_grams and order.volume_ml <= rider.max_volume_ml]
        if not allowed:
            diagnostics[order.order_id] = (
                "NO_FEASIBLE_RIDER_WAREHOUSE_PAIR",
                "No available rider and serving warehouse combination can carry this order.",
                {"weight_grams": order.weight_grams, "volume_ml": order.volume_ml},
            )
            continue
        eligible_vehicle_by_order[order.order_id] = allowed
        feasible_candidates.append(order)
    candidates = feasible_candidates
    if not candidates:
        return [], diagnostics

    # Node 0..D-1 are warehouse depots; remaining nodes are delivery orders.
    node_locations: list[str] = []
    depot_index: dict[int, int] = {}
    for warehouse in candidate_warehouses:
        depot_index[warehouse.warehouse_id] = len(node_locations)
        node_locations.append(f"warehouse:{warehouse.warehouse_id}")
    order_node: dict[int, int] = {}
    order_by_node: dict[int, OrderDemand] = {}
    for order in candidates:
        order_node[order.order_id] = len(node_locations)
        node_locations.append(f"order:{order.order_id}")
        order_by_node[order_node[order.order_id]] = order
    matrix: TravelMatrix = provider.build(node_locations)
    starts = [depot_index[warehouse.warehouse_id] for _, warehouse in vehicles]
    ends = starts.copy()
    manager = pywrapcp.RoutingIndexManager(len(node_locations), len(vehicles), starts, ends)
    routing = pywrapcp.RoutingModel(manager)

    def objective_callback(from_index: int, to_index: int) -> int:
        from_node = manager.IndexToNode(from_index)
        to_node = manager.IndexToNode(to_index)
        return (matrix.distance[from_node][to_node] * settings.optimization_distance_weight
                + matrix.minutes[from_node][to_node] * settings.optimization_time_weight)

    objective_callback_index = routing.RegisterTransitCallback(objective_callback)
    routing.SetArcCostEvaluatorOfAllVehicles(objective_callback_index)
    routing.SetFixedCostOfAllVehicles(settings.route_activation_penalty)

    def time_callback(from_index: int, to_index: int) -> int:
        from_node = manager.IndexToNode(from_index)
        to_node = manager.IndexToNode(to_index)
        service = settings.delivery_service_minutes if from_node in order_by_node else 0
        return matrix.minutes[from_node][to_node] + service

    time_callback_index = routing.RegisterTransitCallback(time_callback)
    routing.AddDimension(time_callback_index, slot.end_minute - slot.start_minute, 24 * 60, False, "Time")
    time_dimension = routing.GetDimensionOrDie("Time")
    for node, order in order_by_node.items():
        time_dimension.CumulVar(manager.NodeToIndex(node)).SetRange(slot.start_minute, slot.end_minute)
        index = manager.NodeToIndex(node)
        routing.AddVariableMinimizedByFinalizer(time_dimension.CumulVar(index))
        routing.AddDisjunction([index], UNASSIGNED_PENALTY)
        # OR-Tools 9.15's pywrapcp span binding rejects SetAllowedVehiclesForIndex;
        # constrain the vehicle variable directly and retain -1 for this dropped node.
        routing.VehicleVar(index).SetValues(eligible_vehicle_by_order[order.order_id] + [-1])

    solver = routing.solver()
    for rider in candidate_riders:
        choices = [routing.ActiveVehicleVar(index) for index, (option, _) in enumerate(vehicles)
                   if option.rider_id == rider.rider_id]
        if choices:
            solver.Add(sum(choices) <= 1)

    def add_capacity_dimension(label: str, demand_attr: str, limit_attr: str) -> None:
        def demand_callback(from_index: int) -> int:
            node = manager.IndexToNode(from_index)
            order = order_by_node.get(node)
            return getattr(order, demand_attr) if order else 0

        callback_index = routing.RegisterUnaryTransitCallback(demand_callback)
        capacities = [getattr(rider, limit_attr) for rider, _ in vehicles]
        routing.AddDimensionWithVehicleCapacity(callback_index, 0, capacities, True, label)

    add_capacity_dimension("Weight", "weight_grams", "max_weight_grams")
    add_capacity_dimension("Volume", "volume_ml", "max_volume_ml")

    # Shared inventory and warehouse throughput constraints span all vehicle variants
    # that depart from a given warehouse.
    vehicle_indices_by_warehouse: dict[int, list[int]] = {}
    for vehicle_index, (_, warehouse) in enumerate(vehicles):
        vehicle_indices_by_warehouse.setdefault(warehouse.warehouse_id, []).append(vehicle_index)
        start = routing.Start(vehicle_index)
        end = routing.End(vehicle_index)
        earliest = max(slot.start_minute, rider_ready_minute.get(vehicles[vehicle_index][0].rider_id, slot.start_minute))
        time_dimension.CumulVar(start).SetRange(min(earliest, slot.end_minute), slot.end_minute)
        time_dimension.CumulVar(end).SetRange(slot.start_minute, slot.end_minute)
        routing.AddVariableMinimizedByFinalizer(time_dimension.CumulVar(start))
        routing.AddVariableMinimizedByFinalizer(time_dimension.CumulVar(end))

    all_product_ids = {product_id for order in candidates for product_id in order.product_quantities}
    for warehouse in candidate_warehouses:
        vehicle_indices = vehicle_indices_by_warehouse.get(warehouse.warehouse_id, [])
        for product_id in all_product_ids:
            terms = []
            for order in candidates:
                quantity = order.product_quantities.get(product_id, 0)
                if quantity == 0 or warehouse.warehouse_id not in allowed_warehouse_ids[order.order_id]:
                    continue
                node_index = manager.NodeToIndex(order_node[order.order_id])
                for vehicle_index in vehicle_indices:
                    if vehicle_index in eligible_vehicle_by_order[order.order_id]:
                        terms.append(quantity * solver.IsEqualCstVar(routing.VehicleVar(node_index), vehicle_index))
            if terms:
                solver.Add(sum(terms) <= stock_limits.get((warehouse.warehouse_id, product_id), 0))
        if warehouse.loading_capacity_orders is not None:
            terms = []
            for order in candidates:
                if warehouse.warehouse_id not in allowed_warehouse_ids[order.order_id]:
                    continue
                node_index = manager.NodeToIndex(order_node[order.order_id])
                for vehicle_index in vehicle_indices:
                    if vehicle_index in eligible_vehicle_by_order[order.order_id]:
                        terms.append(solver.IsEqualCstVar(routing.VehicleVar(node_index), vehicle_index))
            if terms:
                solver.Add(sum(terms) <= warehouse.loading_capacity_orders)

    parameters = pywrapcp.DefaultRoutingSearchParameters()
    parameters.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    parameters.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    parameters.time_limit.seconds = time_limit_seconds or settings.optimizer_time_limit_seconds
    solution = routing.SolveWithParameters(parameters)
    if solution is None:
        for order in candidates:
            diagnostics[order.order_id] = (
                "SOLVER_NO_FEASIBLE_SOLUTION", "The solver did not find a feasible route within its search limit.",
                {"slot_id": slot.slot_id},
            )
        return [], diagnostics

    routes: list[RouteResult] = []
    routed_order_ids: set[int] = set()
    for vehicle_index, (rider, warehouse) in enumerate(vehicles):
        if not routing.IsVehicleUsed(solution, vehicle_index):
            continue
        index = routing.Start(vehicle_index)
        departure = solution.Value(time_dimension.CumulVar(index))
        previous_node = manager.IndexToNode(index)
        stops: list[RouteStopResult] = []
        total_distance = 0
        total_weight = 0
        total_volume = 0
        while not routing.IsEnd(index):
            next_index = solution.Value(routing.NextVar(index))
            next_node = manager.IndexToNode(next_index)
            total_distance += matrix.distance[previous_node][next_node]
            if next_node in order_by_node:
                order = order_by_node[next_node]
                arrival = solution.Value(time_dimension.CumulVar(next_index))
                stops.append(RouteStopResult(
                    order_id=order.order_id, sequence=len(stops) + 1, arrival_minute=arrival,
                    travel_from_previous_minutes=matrix.minutes[previous_node][next_node],
                    distance_from_previous_units=matrix.distance[previous_node][next_node]))
                routed_order_ids.add(order.order_id)
                total_weight += order.weight_grams
                total_volume += order.volume_ml
            index = next_index
            previous_node = next_node
        return_minute = solution.Value(time_dimension.CumulVar(index))
        if not stops:
            continue
        routes.append(RouteResult(
            warehouse_id=warehouse.warehouse_id, rider_id=rider.rider_id, slot_id=slot.slot_id,
            departure_minute=departure, return_minute=return_minute,
            total_distance_units=total_distance, stop_count=len(stops), total_weight_grams=total_weight,
            total_volume_ml=total_volume, stops=tuple(stops)))
    for order in candidates:
        if order.order_id not in routed_order_ids:
            diagnostics[order.order_id] = (
                "ROUTE_CAPACITY_OR_TIME_WINDOW_INFEASIBLE",
                "Warehouse stock and individual rider checks passed, but route capacity, shared stock, loading throughput, or the slot time window prevented assignment.",
                {"slot_id": slot.slot_id, "candidate_warehouse_ids": sorted(allowed_warehouse_ids[order.order_id])},
            )
    return routes, diagnostics


def route_local_datetime(delivery_date: date, minute_of_day: int) -> datetime:
    return datetime.combine(delivery_date, time.min, ZoneInfo(settings.default_timezone)) + timedelta(minutes=minute_of_day)
