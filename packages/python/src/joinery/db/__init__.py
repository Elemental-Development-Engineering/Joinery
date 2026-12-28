"""SQLite engine, readiness, and app-owned Alembic migration helpers."""

from joinery.db.engine import (
    BEGIN_OPTION,
    WRITE_OPTIONS,
    apply_pragmas,
    create_db_engine,
    make_private_dirs,
)
from joinery.db.migrations import (
    MigrationError,
    MigrationResult,
    SchemaState,
    SchemaStatus,
    UnsupportedRevisionError,
    alembic_config,
    current_revisions,
    head_revisions,
    restore_snapshot,
    schema_status,
    snapshot_sqlite_database,
    upgrade_database,
)
from joinery.db.readiness import ReadinessReport, check_database_ready, check_storage_writable

__all__ = [
    "BEGIN_OPTION",
    "WRITE_OPTIONS",
    "MigrationError",
    "MigrationResult",
    "ReadinessReport",
    "SchemaState",
    "SchemaStatus",
    "UnsupportedRevisionError",
    "alembic_config",
    "apply_pragmas",
    "check_database_ready",
    "check_storage_writable",
    "create_db_engine",
    "current_revisions",
    "head_revisions",
    "make_private_dirs",
    "restore_snapshot",
    "schema_status",
    "snapshot_sqlite_database",
    "upgrade_database",
]
