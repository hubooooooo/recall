"""Adversarial stage-2 coverage; HTTP cases are run by the lead outside the sandbox."""
import importlib
import uuid
from datetime import datetime, timezone

import pytest
from sqlalchemy import delete, inspect, select, update

from app import db
from app.data_access import NotFound, user_scope, system_scope
from app.data_access.session import SessionLocal, _PRIVATE_TABLES, owner_column

MODULES = ("app.data_access.brain",)
for module in MODULES:
    importlib.import_module(module)
MODELS = sorted((m.class_ for m in db.Base.registry.mappers
                 if owner_column(m.class_) is not None), key=lambda m: m.__tablename__)


def make_row(model, owner):
    values = {owner_column(model).key: owner}
    for column in model.__table__.columns:
        if column.key in values or column.default is not None or column.nullable:
            continue
        if column.primary_key and column.type.python_type is int:
            continue
        kind = column.type.python_type
        values[column.key] = (uuid.uuid4().hex if kind is str else
                              datetime.now(timezone.utc) if kind is datetime else
                              False if kind is bool else 0)
    return model(**values)


@pytest.mark.parametrize("model", MODELS, ids=lambda model: model.__tablename__)
def test_each_store_read_update_delete_and_forged_insert(model):
    """The session actually used by stores filters IDs even without caller predicates."""
    db.init_db()
    a, b = uuid.uuid4().hex, uuid.uuid4().hex
    column = owner_column(model)
    with user_scope(a), SessionLocal.begin() as session:
        row = make_row(model, a)
        session.add(row)
        session.flush()
        identity = inspect(row).identity
        pk = list(model.__table__.primary_key.columns)
        predicate = [getattr(model, c.key) == v for c, v in zip(pk, identity)]
    with user_scope(b), SessionLocal.begin() as session:
        assert session.get(model, identity) is None
        assert session.scalars(select(model).where(*predicate)).all() == []
        field = next(c for c in model.__table__.columns
                     if not c.primary_key and c.key != column.key)
        assert session.execute(update(model).where(*predicate).values(
            {field.key: getattr(model, field.key)})).rowcount == 0
        assert session.execute(delete(model).where(*predicate)).rowcount == 0
    with user_scope(b), SessionLocal() as session:
        session.add(make_row(model, a))
        with pytest.raises(NotFound):
            session.flush()
    with user_scope(a), SessionLocal.begin() as session:
        assert session.get(model, identity) is not None
        assert session.execute(delete(model).where(*predicate)).rowcount == 1
        assert session.get(model, identity) is None


def test_private_table_inventory_is_complete():
    assert {m.__tablename__ for m in MODELS} == _PRIVATE_TABLES


def test_core_private_queries_cannot_bypass_owner_filters():
    from sqlalchemy import select
    with user_scope("B"), SessionLocal() as session:
        with pytest.raises(NotFound):
            session.execute(select(db.UserProfile.__table__))


def _store_rows(model):
    """Snapshot all persisted fields under the caller's scope, including timestamps."""
    with SessionLocal() as session:
        return [{c.key: getattr(row, c.key) for c in model.__table__.columns}
                for row in session.scalars(select(model).order_by(*model.__table__.primary_key))]


@pytest.mark.parametrize("kind", ["same_table", "nested", "alias_where"])
def test_core_references_cannot_borrow_another_orm_scope(kind):
    from sqlalchemy import literal
    from sqlalchemy.orm import aliased
    table = db.UserProfile.__table__
    if kind == "same_table":
        query = select(db.UserProfile, table)
    elif kind == "nested":
        query = select(db.UserProfile).where(select(literal(1)).select_from(table).exists())
    else:
        query = select(aliased(db.UserProfile)).where(table.c.user_id == "A")
    with user_scope("B"), SessionLocal() as session:
        with pytest.raises(NotFound):
            session.execute(query)


def test_orm_projection_alias_and_nested_queries_remain_owner_filtered():
    from sqlalchemy import func, literal
    from sqlalchemy.orm import aliased
    a, b = uuid.uuid4().hex, uuid.uuid4().hex
    with user_scope(a):
        db.save_profile(a, {"city": "private A"})
    with user_scope(b), SessionLocal() as session:
        alias = aliased(db.UserProfile)
        assert session.scalars(select(alias).where(alias.user_id == a)).all() == []
        assert session.scalar(select(func.count(db.UserProfile.user_id)).where(db.UserProfile.user_id == a)) == 0
        assert session.execute(select(literal(1)).where(db.UserProfile.user_id == a)).all() == []
