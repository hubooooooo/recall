"""AC4 stage 1: trusted identity and private persistence isolation."""
import sqlite3
import uuid

import pytest
from sqlalchemy import select
from langgraph.checkpoint.base import empty_checkpoint

from app import db
from app.data_access import IdentityRequired, NotFound, current_user, system_scope, user_scope
from app.data_access.session import scope_flush


@pytest.fixture
def owners():
    return tuple(uuid.uuid4().hex for _ in range(2))


def test_profile_data_read_requires_identity_and_hides_foreign_owner(owners):
    a, b = owners
    with user_scope(b):
        db.save_profile(b, {"name": "other-owner"})
        assert db.read_profile_data(b) == {"name": "other-owner"}
    with pytest.raises(IdentityRequired):
        db.read_profile_data(b)
    with user_scope(a):
        assert db.read_profile_data(b) == db.read_profile_data(uuid.uuid4().hex) == {}


@pytest.mark.parametrize("operation", ["update", "ordered_update", "query_update", "insert", "insert_many", "insert_inline_many", "bulk_insert", "bulk_update", "bulk_save"])
def test_bulk_writes_cannot_transfer_or_insert_foreign_ownership(owners, operation):
    from sqlalchemy import insert, update
    a, b = owners
    with user_scope(a):
        db.save_profile(a, {"city": "A"})
        with db.SessionLocal() as session:
            with pytest.raises(NotFound):
                if operation == "update":
                    session.execute(update(db.UserProfile).values(user_id=b))
                elif operation == "ordered_update":
                    session.execute(update(db.UserProfile).ordered_values((db.UserProfile.user_id, b)))
                elif operation == "query_update":
                    session.query(db.UserProfile).update({"user_id": b})
                elif operation == "insert":
                    session.execute(insert(db.UserProfile).values(user_id=b, profile_json="{}"))
                elif operation == "insert_many":
                    session.execute(insert(db.UserProfile), [{"user_id": a}, {"user_id": b}])
                elif operation == "insert_inline_many":
                    session.execute(insert(db.UserProfile).values([{"user_id": a}, {"user_id": b}]))
                elif operation == "bulk_insert":
                    session.bulk_insert_mappings(db.UserProfile, [{"user_id": b}])
                elif operation == "bulk_update":
                    session.bulk_update_mappings(db.UserProfile, [{"user_id": b, "profile_json": "{}"}])
                else:
                    session.bulk_save_objects([db.UserProfile(user_id=b, profile_json="{}")])
            session.rollback()
        assert db.get_profile(a)["city"] == "A"
    with user_scope(b):
        assert db.get_profile(b) == {}


def test_owned_bulk_insert_and_update(owners):
    from sqlalchemy import insert, update
    a, b = owners
    with user_scope(a), db.SessionLocal() as session:
        session.execute(insert(db.UserProfile), [{"user_id": a, "profile_json": '{}'}])
        session.commit()
    with user_scope(b), db.SessionLocal() as session:
        session.execute(update(db.UserProfile).values(profile_json='{"city":"B"}'))
        session.commit()
    with user_scope(a):
        assert db.get_profile(a) == {}


