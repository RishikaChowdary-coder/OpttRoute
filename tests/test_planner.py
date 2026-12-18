from datetime import date

from app.planner import (
    OrderDemand, ProductDemand, RiderOption, SlotOption, WarehouseOption, optimize_slot,
)
from app.travel import SyntheticTestMatrixProvider


def test_synthetic_provider_is_stable_and_explicitly_test_data():
    provider = SyntheticTestMatrixProvider()
    first = provider.build(["warehouse:1", "order:9"])
    second = provider.build(["warehouse:1", "order:9"])
    assert first == second
    assert first.provider_name == "synthetic_test_matrix_v1"
    assert first.distance_unit == "synthetic_distance_units"
    assert first.time_is_synthetic is True


def test_optimizer_builds_feasible_route_with_capacity_and_slot_window():
    provider = SyntheticTestMatrixProvider()
    order = OrderDemand(1, 4, 10, None, (ProductDemand(7, 2, 500, 400),))
    routes, unassigned = optimize_slot(
        delivery_date=date(2026, 12, 19), slot=SlotOption(4, "Early", 300, 360),
        orders=[order], warehouses=[WarehouseOption(2, frozenset({10}), None)],
        riders=[RiderOption(3, 3000, 3000)], available_rider_ids={3},
        rider_ready_minute={}, stock_limits={(2, 7): 10}, provider=provider, time_limit_seconds=2,
    )
    assert not unassigned
    assert len(routes) == 1
    assert routes[0].warehouse_id == 2 and routes[0].rider_id == 3
    assert routes[0].stops[0].order_id == 1
    assert 300 <= routes[0].stops[0].arrival_minute <= 360
    assert routes[0].return_minute <= 360


def test_optimizer_reports_capacity_and_stock_infeasibility():
    provider = SyntheticTestMatrixProvider()
    heavy = OrderDemand(11, 5, 10, None, (ProductDemand(8, 3, 1000, 1000),))
    no_rider_fit, _ = optimize_slot(
        delivery_date=date(2026, 12, 19), slot=SlotOption(5, "Morning", 360, 420),
        orders=[heavy], warehouses=[WarehouseOption(1, frozenset({10}), None)],
        riders=[RiderOption(4, 2000, 4000)], available_rider_ids={4},
        rider_ready_minute={}, stock_limits={(1, 8): 10}, provider=provider, time_limit_seconds=2,
    )
    assert no_rider_fit == []

    routes, unassigned = optimize_slot(
        delivery_date=date(2026, 12, 19), slot=SlotOption(5, "Morning", 360, 420),
        orders=[heavy], warehouses=[WarehouseOption(1, frozenset({10}), None)],
        riders=[RiderOption(4, 5000, 5000)], available_rider_ids={4},
        rider_ready_minute={}, stock_limits={(1, 8): 2}, provider=provider, time_limit_seconds=2,
    )
    assert routes == []
    assert unassigned[11][0] == "INSUFFICIENT_INVENTORY"


def test_shared_inventory_is_not_overallocated_across_riders():
    provider = SyntheticTestMatrixProvider()
    orders = [OrderDemand(i, 2, 10, None, (ProductDemand(9, 1, 100, 100),)) for i in (1, 2)]
    routes, unassigned = optimize_slot(
        delivery_date=date(2026, 12, 19), slot=SlotOption(2, "Early", 300, 360),
        orders=orders, warehouses=[WarehouseOption(5, frozenset({10}), None)],
        riders=[RiderOption(6, 1000, 1000), RiderOption(7, 1000, 1000)],
        available_rider_ids={6, 7}, rider_ready_minute={}, stock_limits={(5, 9): 1},
        provider=provider, time_limit_seconds=2,
    )
    routed = [stop.order_id for route in routes for stop in route.stops]
    assert len(routed) == 1
    assert len(set(routed)) == 1
    assert len(unassigned) == 1
    assert next(iter(unassigned.values()))[0] == "ROUTE_CAPACITY_OR_TIME_WINDOW_INFEASIBLE"
