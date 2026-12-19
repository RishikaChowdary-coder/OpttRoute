"""Real road-distance provider and OR-Tools route solver. No straight-line fallback."""
from dataclasses import dataclass
from typing import Protocol

import httpx


class RoutingProviderUnavailable(RuntimeError):
    pass


class RoadDistanceProvider(Protocol):
    def matrix(self, points: list[tuple[float, float]]) -> tuple[list[list[int]], list[list[int]]]:
        """Return road distance meters and travel time seconds for lon/lat points."""


@dataclass
class OSRMRoadDistanceProvider:
    base_url: str
    timeout_seconds: float = 12.0

    def matrix(self, points: list[tuple[float, float]]) -> tuple[list[list[int]], list[list[int]]]:
        if len(points) <= 1:
            return ([[0]], [[0]]) if points else ([], [])
        coordinates = ";".join(f"{lon},{lat}" for lon, lat in points)
        url = f"{self.base_url.rstrip('/')}/table/v1/driving/{coordinates}"
        try:
            response = httpx.get(url, params={"annotations": "distance,duration"}, timeout=self.timeout_seconds)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise RoutingProviderUnavailable("Configured road-distance provider is unavailable") from exc
        distances, durations = data.get("distances"), data.get("durations")
        if data.get("code") != "Ok" or not distances or not durations:
            raise RoutingProviderUnavailable("Road-distance provider returned no complete matrix")
        expected_size = len(points)
        if (len(distances) != expected_size or len(durations) != expected_size
                or any(len(row) != expected_size for row in distances)
                or any(len(row) != expected_size for row in durations)):
            raise RoutingProviderUnavailable("Road-distance provider returned a malformed matrix")
        if any(value is None for row in distances for value in row) or any(value is None for row in durations for value in row):
            raise RoutingProviderUnavailable("Road-distance provider returned unreachable locations")
        try:
            distance_matrix = [[int(value) for value in row] for row in distances]
            duration_matrix = [[int(value) for value in row] for row in durations]
        except (TypeError, ValueError, OverflowError) as exc:
            raise RoutingProviderUnavailable("Road-distance provider returned invalid matrix values") from exc
        if any(value < 0 for matrix in (distance_matrix, duration_matrix) for row in matrix for value in row):
            raise RoutingProviderUnavailable("Road-distance provider returned negative distance or duration")
        return distance_matrix, duration_matrix


def optimize_single_vehicle(distance_meters: list[list[int]], duration_seconds: list[list[int]],
                            packet_demands: list[int], packet_capacity: int,
                            time_windows_seconds: list[tuple[int, int]] | None = None,
                            stop_service_seconds: int = 300) -> list[int]:
    """Return customer indexes in visit order; node zero is the depot."""
    count = len(distance_meters)
    if count <= 1:
        return []
    if len(packet_demands) != count - 1 or any(demand < 0 for demand in packet_demands) or sum(packet_demands) > packet_capacity:
        raise ValueError("Route packet demand exceeds the configured vehicle capacity")
    if len(duration_seconds) != count or any(len(row) != count for row in distance_meters + duration_seconds):
        raise ValueError("Road distance and travel time matrices must be square and have matching dimensions")
    windows = time_windows_seconds or [(0, 24 * 60 * 60)] * (count - 1)
    if len(windows) != count - 1:
        raise ValueError("A delivery window is required for each customer")
    if any(start < 0 or end < start for start, end in windows):
        raise ValueError("Delivery windows must have a nonnegative start no later than their end")
    try:
        from ortools.constraint_solver import pywrapcp, routing_enums_pb2
    except ImportError as exc:
        raise RoutingProviderUnavailable("OR-Tools is required for route optimization") from exc
    manager = pywrapcp.RoutingIndexManager(count, 1, 0)
    routing = pywrapcp.RoutingModel(manager)

    def distance(from_index, to_index):
        return int(distance_meters[manager.IndexToNode(from_index)][manager.IndexToNode(to_index)])

    distance_idx = routing.RegisterTransitCallback(distance)
    routing.SetArcCostEvaluatorOfAllVehicles(distance_idx)

    def duration(from_index, to_index):
        from_node = manager.IndexToNode(from_index)
        to_node = manager.IndexToNode(to_index)
        service_seconds = stop_service_seconds if from_node != 0 else 0
        return int(duration_seconds[from_node][to_node]) + service_seconds

    duration_idx = routing.RegisterTransitCallback(duration)
    routing.AddDimension(duration_idx, 24 * 60 * 60, 24 * 60 * 60, False, "DeliveryTime")
    time_dimension = routing.GetDimensionOrDie("DeliveryTime")
    for customer_index, (start, end) in enumerate(windows, start=1):
        time_dimension.CumulVar(manager.NodeToIndex(customer_index)).SetRange(int(start), int(end))
    time_dimension.CumulVar(routing.Start(0)).SetRange(0, 24 * 60 * 60)

    def demand(index):
        node = manager.IndexToNode(index)
        return 0 if node == 0 else int(packet_demands[node - 1])

    demand_idx = routing.RegisterUnaryTransitCallback(demand)
    routing.AddDimensionWithVehicleCapacity(demand_idx, 0, [packet_capacity], True, "Capacity")
    search = pywrapcp.DefaultRoutingSearchParameters()
    search.first_solution_strategy = routing_enums_pb2.FirstSolutionStrategy.PATH_CHEAPEST_ARC
    search.local_search_metaheuristic = routing_enums_pb2.LocalSearchMetaheuristic.GUIDED_LOCAL_SEARCH
    search.time_limit.seconds = 2
    solution = routing.SolveWithParameters(search)
    if solution is None:
        raise ValueError("No feasible route found for configured capacity")
    order, index = [], routing.Start(0)
    while not routing.IsEnd(index):
        node = manager.IndexToNode(index)
        if node:
            order.append(node - 1)
        index = solution.Value(routing.NextVar(index))
    return order
