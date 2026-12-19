from app.schema_compatibility import legacy_schema_conflicts


def test_legacy_user_schema_is_rejected_before_migrations():
    conflicts = legacy_schema_conflicts({
        "users": {"id", "email", "display_name", "active", "password_hash", "role"},
        "orders": {"id", "customer_id"},
    })
    assert len(conflicts) == 1
    assert "legacy OptRoute identity schema" in conflicts[0]
    assert "full_name" in conflicts[0]


def test_current_or_empty_database_is_not_flagged_as_legacy():
    assert legacy_schema_conflicts({}) == []
    assert legacy_schema_conflicts({
        "users": {"id", "email", "full_name", "is_active", "password_hash", "role"},
    }) == []


def test_legacy_planning_tables_alone_block_migrations():
    conflicts = legacy_schema_conflicts({
        "users": {"id", "email", "full_name", "is_active", "password_hash", "role"},
        "plan_routes": {"id", "plan_version_id", "warehouse_id"},
    })
    assert len(conflicts) == 1
    assert "legacy-only OptRoute planning tables" in conflicts[0]
