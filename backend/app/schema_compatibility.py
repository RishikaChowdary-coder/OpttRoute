"""Read-only guards for databases created by the previous OptRoute API."""

from collections.abc import Mapping, Set


LEGACY_USER_COLUMNS = frozenset({"id", "display_name", "active", "password_hash", "role"})
CURRENT_USER_COLUMNS = frozenset({"id", "full_name", "is_active", "password_hash", "role"})
LEGACY_ONLY_TABLE_MARKERS = frozenset({
    "warehouse_areas", "plan_routes", "plan_stops", "plan_unassigned",
    "planning_jobs", "rider_stop_events",
})


def legacy_schema_conflicts(tables: Mapping[str, Set[str]]) -> list[str]:
    """Return known incompatible legacy table signatures; never changes schema/data."""
    conflicts: list[str] = []
    user_columns = set(tables.get("users", set()))
    if user_columns and ("display_name" in user_columns or "active" in user_columns):
        missing = sorted(CURRENT_USER_COLUMNS - user_columns)
        conflicts.append(
            "users table matches the legacy OptRoute identity schema "
            f"(missing current columns: {', '.join(missing)})."
        )
    legacy_markers = sorted(LEGACY_ONLY_TABLE_MARKERS.intersection(tables))
    if legacy_markers and not conflicts:
        conflicts.append(
            "Database contains legacy-only OptRoute planning tables "
            f"({', '.join(legacy_markers)})."
        )
    return conflicts
