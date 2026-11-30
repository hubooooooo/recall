"""Additive schema upgrades for the second-brain tables (design §13.3-1).

``create_all`` creates missing tables but never touches existing ones, and the
owner's database already holds content. On start-up this adds every column a
brain model declares but the SQLite table lacks, with ``ALTER TABLE … ADD
COLUMN``. It only ever adds columns: nothing is dropped, renamed or retyped.
Columns with a scalar default get it as their SQL default (NOT NULL is kept);
the rest are added as nullable. Postgres is provisioned by the owner migration.
"""
from __future__ import annotations

import logging

from sqlalchemy import inspect
from sqlalchemy.exc import OperationalError

log = logging.getLogger("app.data_access.brain_migrate")


def _sql_default(column) -> str | None:
    default = column.default
    if default is None or not getattr(default, "is_scalar", False):
        return None
    value = default.arg
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return "'" + value.replace("'", "''") + "'"
    return None


def add_missing_columns(connection, metadata) -> list[str]:
    """Add brain_* columns that the models declare but the database lacks. Returns "table.column" names."""
    if connection.dialect.name != "sqlite":
        return []
    inspector = inspect(connection)
    existing_tables = set(inspector.get_table_names())
    added: list[str] = []
    for name, table in metadata.tables.items():
        if not name.startswith("brain_") or name not in existing_tables:
            continue
        have = {c["name"] for c in inspector.get_columns(name)}
        for column in table.columns:
            if column.name in have or column.primary_key:
                continue
            ddl = f'ALTER TABLE "{name}" ADD COLUMN "{column.name}" {column.type.compile(connection.dialect)}'
            default = _sql_default(column)
            if default is not None:
                ddl += f" DEFAULT {default}" + ("" if column.nullable else " NOT NULL")
            try:
                connection.exec_driver_sql(ddl)
            except OperationalError as exc:  # the other process (web / worker) added it first
                if "duplicate column" not in str(exc).lower():
                    raise
                continue
            added.append(f"{name}.{column.name}")
    if added:
        log.info("brain schema upgraded: added %s", ", ".join(added))
    return added
