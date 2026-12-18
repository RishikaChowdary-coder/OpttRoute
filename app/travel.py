"""Travel matrix abstraction. The included provider is test data, not road routing."""
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol

from app.config import settings


@dataclass(frozen=True)
class TravelMatrix:
    locations: tuple[str, ...]
    distance: tuple[tuple[int, ...], ...]
    minutes: tuple[tuple[int, ...], ...]
    provider_name: str
    distance_unit: str
    time_is_synthetic: bool


class TravelMatrixProvider(Protocol):
    name: str
    distance_unit: str
    time_is_synthetic: bool

    def build(self, locations: list[str]) -> TravelMatrix: ...


class SyntheticTestMatrixProvider:
    """Deterministic virtual matrix for tests and demos; values describe no real roads."""

    name = "synthetic_test_matrix_v1"
    distance_unit = "synthetic_distance_units"
    time_is_synthetic = True

    @staticmethod
    def _pair_values(origin: str, destination: str) -> tuple[int, int]:
        if origin == destination:
            return 0, 0
        digest = sha256(f"{origin}>{destination}".encode("utf-8")).digest()
        virtual_distance = 250 + int.from_bytes(digest[:4], "big") % 1751
        virtual_minutes = 2 + int.from_bytes(digest[4:8], "big") % 14
        return virtual_distance, virtual_minutes

    def build(self, locations: list[str]) -> TravelMatrix:
        size = len(locations)
        distances: list[tuple[int, ...]] = []
        times: list[tuple[int, ...]] = []
        for origin in locations:
            pairs = [self._pair_values(origin, destination) for destination in locations]
            distances.append(tuple(pair[0] for pair in pairs))
            times.append(tuple(pair[1] for pair in pairs))
        return TravelMatrix(tuple(locations), tuple(distances), tuple(times), self.name,
                            self.distance_unit, self.time_is_synthetic)


def get_travel_provider(name: str | None = None) -> TravelMatrixProvider:
    provider_name = name or settings.travel_provider_name
    if provider_name == SyntheticTestMatrixProvider.name:
        return SyntheticTestMatrixProvider()
    raise ValueError(f"Travel provider is not configured: {provider_name}")
