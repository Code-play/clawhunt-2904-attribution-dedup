"""DDL assertions: the migration itself must carry the guarantees.

These tests read the live PostgreSQL catalogue, so they fail if the partial
unique index, the CHECK constraints or the foreign keys are missing - the
service layer alone cannot enforce them under concurrency.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from refattr.config import Settings

from .support import make_filer, make_report


def _indexdef(engine, name: str) -> str:
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND indexname = :n"),
            {"n": name},
        ).scalar_one_or_none()
    assert row is not None, f"index {name} is missing"
    return row


def test_alembic_head_is_applied(engine) -> None:
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
    assert version == "0001"


def test_partial_unique_index_exists_and_is_partial(engine) -> None:
    definition = _indexdef(engine, "ux_ref_prospect_key_active")
    assert "UNIQUE INDEX" in definition
    assert "(org_id, key_type, key_value)" in definition
    assert "WHERE" in definition
    assert "is_active" in definition
    assert "deleted_at IS NULL" in definition


def test_two_active_keys_for_the_same_value_are_rejected_by_the_database(
    engine, session, settings: Settings, org_id: uuid.UUID, site_id: uuid.UUID, clock
) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州索引约束有限公司", uscc="91330100IDX01K", phone="12900000001",
    )
    session.commit()

    insert = text(
        """
        INSERT INTO ref_prospect_key
            (id, org_id, site_id, report_id, key_type, key_value, is_active, created_at, updated_at)
        VALUES
            (:id, :org, :site, :report, 'uscc', '91330100IDX01K', true, now(), now())
        """
    )
    params = {"org": org_id, "site": site_id, "report": report.id}
    with engine.begin() as conn:
        conn.execute(insert, {"id": uuid.uuid4(), **params})
        with pytest.raises(IntegrityError):
            conn.execute(insert, {"id": uuid.uuid4(), **params})


def test_inactive_or_deleted_keys_do_not_conflict(engine, session, settings, org_id, site_id, clock) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州索引释放有限公司", uscc="91330100IDX02K", phone="12900000002",
    )
    session.commit()

    insert = text(
        """
        INSERT INTO ref_prospect_key
            (id, org_id, site_id, report_id, key_type, key_value, is_active, released_at, created_at, updated_at)
        VALUES
            (:id, :org, :site, :report, 'uscc', '91330100IDX02K', :active, :released_at, now(), now())
        """
    )
    with engine.begin() as conn:
        conn.execute(
            insert,
            {"id": uuid.uuid4(), "org": org_id, "site": site_id, "report": report.id,
             "active": False, "released_at": clock()},
        )
        # A second inactive row is legal: the partial index only covers active rows.
        conn.execute(
            insert,
            {"id": uuid.uuid4(), "org": org_id, "site": site_id, "report": report.id,
             "active": False, "released_at": clock()},
        )


def test_status_check_constraint_exists(engine, session, settings, org_id, site_id, clock) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州状态约束有限公司", uscc="91330100CHK01K", phone="12900000003",
    )
    session.commit()
    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(
                text("UPDATE ref_report SET status = 'bogus' WHERE id = :id"), {"id": report.id}
            )


def test_accepted_requires_a_locked_rule_and_window(engine, session, settings, org_id, site_id, clock) -> None:
    filer = make_filer(session, org_id=org_id, site_id=site_id)
    report = make_report(
        session, org_id=org_id, site_id=site_id, filer=filer, settings=settings,
        enterprise_name="杭州保护约束有限公司", uscc="91330100CHK02K", phone="12900000004",
    )
    session.commit()
    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(
                text("UPDATE ref_report SET status = 'accepted' WHERE id = :id"), {"id": report.id}
            )


def test_prospect_key_foreign_key_is_enforced(engine, org_id, site_id) -> None:
    with engine.begin() as conn:
        with pytest.raises(IntegrityError):
            conn.execute(
                text(
                    """
                    INSERT INTO ref_prospect_key
                        (id, org_id, site_id, report_id, key_type, key_value, is_active,
                         created_at, updated_at)
                    VALUES
                        (:id, :org, :site, :report, 'uscc', 'X', true, now(), now())
                    """
                ),
                {"id": uuid.uuid4(), "org": org_id, "site": site_id, "report": uuid.uuid4()},
            )
