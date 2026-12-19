import pytest

from app.routing import OSRMRoadDistanceProvider, optimize_single_vehicle, RoutingProviderUnavailable


def test_osrm_adapter_returns_road_meters_and_duration(monkeypatch):
    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {"code": "Ok", "distances": [[0, 1350], [1400, 0]], "durations": [[0, 190], [210, 0]]}
    seen = {}
    def fake_get(url, params, timeout):
        seen.update(url=url, params=params, timeout=timeout)
        return Response()
    monkeypatch.setattr("app.routing.httpx.get", fake_get)
    distance, duration = OSRMRoadDistanceProvider("https://routing.example").matrix([(78.4, 17.4), (78.41, 17.41)])
    assert distance == [[0, 1350], [1400, 0]]
    assert duration == [[0, 190], [210, 0]]
    assert seen["params"] == {"annotations": "distance,duration"}


def test_osrm_adapter_fails_closed_for_incomplete_or_malformed_matrix(monkeypatch):
    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {"code": "Ok", "distances": [[0, None], [None, 0]],
                    "durations": [[0, 10], [10, 0]]}
    monkeypatch.setattr("app.routing.httpx.get", lambda *args, **kwargs: Response())
    with pytest.raises(RoutingProviderUnavailable, match="unreachable"):
        OSRMRoadDistanceProvider("https://routing.example").matrix([(1, 1), (2, 2)])


def test_optimizer_rejects_packet_capacity_violation():
    with pytest.raises(ValueError, match="capacity"):
        optimize_single_vehicle([[0, 10], [10, 0]], [[0, 5], [5, 0]], [3], packet_capacity=2)


def test_optimizer_rejects_invalid_time_windows():
    with pytest.raises(ValueError, match="window"):
        optimize_single_vehicle([[0, 10], [10, 0]], [[0, 5], [5, 0]], [1], packet_capacity=2,
                                time_windows_seconds=[(600, 300)])


def test_ortools_solver_respects_capacity_and_windows():
    pytest.importorskip("ortools")
    distance = [[0, 5, 8], [5, 0, 4], [8, 4, 0]]
    duration = [[0, 60, 120], [60, 0, 60], [120, 60, 0]]
    order = optimize_single_vehicle(distance, duration, [1, 2], packet_capacity=3,
                                    time_windows_seconds=[(0, 1000), (0, 1000)])
    assert sorted(order) == [0, 1]
