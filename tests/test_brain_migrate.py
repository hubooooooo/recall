"""Additive upgrades of an existing brain database (design §13.3-1)."""
import sqlite3

from sqlalchemy import create_engine

from app.data_access.brain_migrate import add_missing_columns
from app.db import Base


def test_missing_columns_are_added_and_data_is_kept(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as raw:  # a phase-1 brain_topics table and one row
        raw.execute("CREATE TABLE brain_topics (id INTEGER PRIMARY KEY, user_id VARCHAR(128) NOT NULL, "
                    "category_code VARCHAR(16), name VARCHAR(128), description TEXT, page_md TEXT, "
                    "item_count INTEGER, created_at DATETIME)")
        raw.execute("INSERT INTO brain_topics (user_id, name, item_count) VALUES ('u', 'RAG', 3)")
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as connection:
        added = add_missing_columns(connection, Base.metadata)
    assert "brain_topics.page_stale" in added and "brain_topics.embedding" in added
    assert not any(a.startswith("brain_items.") for a in added)  # tables that do not exist are left to create_all
    with engine.begin() as connection:
        assert add_missing_columns(connection, Base.metadata) == []  # idempotent
    with sqlite3.connect(path) as raw:
        assert raw.execute("SELECT name, item_count, page_stale, page_json, embedding FROM brain_topics").fetchall() == [
            ("RAG", 3, 0, "", None)]


def test_string_columns_fit_the_postgres_isolation_samples():
    """tests/test_pg_rls.py writes "<owner>-<column>" into every column; Postgres enforces
    VARCHAR lengths that SQLite ignores, so check them here too."""
    from sqlalchemy import String

    from app.data_access import brain  # noqa: F401

    short = [f"{name}.{c.name}" for name, table in Base.metadata.tables.items() if name.startswith("brain_")
             for c in table.columns
             if isinstance(c.type, String) and c.type.length and len(f"A-{c.name}") > c.type.length]
    assert short == []
