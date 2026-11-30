"""Acceptance criterion 1: twenty rounds of concurrent filing, one winner each.

"1. When two filers submit the same enterprise simultaneously, only one filing
is accepted in each of the 20 rounds of concurrency testing"

The two filings are created before the barrier and decided in two independent
sessions on two threads, so both transactions really overlap; the partial unique
index on active ``prospect_keys`` is what lets exactly one commit through.
"""

from __future__ import annotations

import threading
import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from refattr.config import Settings
from refattr.leads import StubLeadDirectory
from refattr.models import ProspectKey, Report
from refattr.services import decide_attribution

from .support import accepted_reports, active_keys, make_filer, make_report

ROUNDS = 20
THREAD_TIMEOUT_SECONDS = 60


def _decide_in_thread(
    session_factory: sessionmaker[Session],
    report_id: uuid.UUID,
    settings: Settings,
    org_id: uuid.UUID,
    now,
    barrier: threading.Barrier,
    results: list,
    index: int,
) -> None:
    session = session_factory()
    try:
        barrier.wait(timeout=THREAD_TIMEOUT_SECONDS)
        results[index] = decide_attribution(
            session,
            report_id,
            now=now,
            settings=settings,
            lead_directory=StubLeadDirectory(),
            org_id=org_id,
        )
        session.commit()
    except Exception as exc:  # pragma: no cover - surfaced by the assertions below
        session.rollback()
        results[index] = exc
    finally:
        session.close()


@pytest.mark.acceptance
def test_twenty_rounds_single_accept(
    session_factory: sessionmaker[Session],
    settings: Settings,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    clock,
) -> None:
    session = session_factory()
    try:
        filer_a = make_filer(session, org_id=org_id, site_id=site_id, name="渠道甲")
        filer_b = make_filer(session, org_id=org_id, site_id=site_id, name="渠道乙", kind="referrer")
        session.commit()

        for round_no in range(ROUNDS):
            enterprise = f"杭州并发验证企业{round_no:02d}有限公司"
            uscc = f"91330100CONC{round_no:04d}K"
            first = make_report(
                session,
                org_id=org_id,
                site_id=site_id,
                filer=filer_a,
                settings=settings,
                enterprise_name=enterprise,
                uscc=uscc,
                phone=f"1380000{round_no:04d}",
            )
            second = make_report(
                session,
                org_id=org_id,
                site_id=site_id,
                filer=filer_b,
                settings=settings,
                enterprise_name=enterprise,
                uscc=uscc,
                phone=f"1390000{round_no:04d}",
            )
            session.commit()

            barrier = threading.Barrier(2)
            results: list = [None, None]
            threads = [
                threading.Thread(
                    target=_decide_in_thread,
                    args=(
                        session_factory,
                        report.id,
                        settings,
                        org_id,
                        clock(),
                        barrier,
                        results,
                        index,
                    ),
                )
                for index, report in enumerate((first, second))
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=THREAD_TIMEOUT_SECONDS)

            failures = [r for r in results if isinstance(r, BaseException)]
            assert not failures, f"round {round_no}: decisions raised {failures!r}"

            accepted = [r for r in results if r.status == "accepted"]
            rejected = [r for r in results if r.status == "rejected"]
            assert len(accepted) == 1, f"round {round_no}: accepted={len(accepted)} {results!r}"
            assert len(rejected) == 1, f"round {round_no}: rejected={len(rejected)} {results!r}"
            assert rejected[0].reason_code == "rejected_duplicate"

            # The constraint is enforced by the database, not just by this test:
            # exactly one active key per (org, key_type, key_value).
            assert active_keys(session, org_id=org_id, key_type="uscc", key_value=uscc) == 1
            assert accepted_reports(session, org_id=org_id, key_value=uscc) == 1
            # The duplicate answer carries the winner's first filing time only.
            assert rejected[0].first_reported_at == accepted[0].first_reported_at
    finally:
        session.close()


@pytest.mark.acceptance
def test_loser_key_is_not_persisted(
    session_factory: sessionmaker[Session],
    settings: Settings,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    clock,
) -> None:
    """The losing transaction must not leave half-written keys behind."""
    session = session_factory()
    try:
        filer_a = make_filer(session, org_id=org_id, site_id=site_id)
        filer_b = make_filer(session, org_id=org_id, site_id=site_id)
        first = make_report(session, org_id=org_id, site_id=site_id, filer=filer_a, settings=settings,
                            enterprise_name="杭州键位校验有限公司", uscc="91330100KEYCHECK01K",
                            phone="13700000001")
        second = make_report(session, org_id=org_id, site_id=site_id, filer=filer_b, settings=settings,
                             enterprise_name="杭州键位校验有限公司", uscc="91330100KEYCHECK01K",
                             phone="13700000002")
        session.commit()

        barrier = threading.Barrier(2)
        results: list = [None, None]
        threads = [
            threading.Thread(
                target=_decide_in_thread,
                args=(session_factory, report.id, settings, org_id, clock(), barrier, results, i),
            )
            for i, report in enumerate((first, second))
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=THREAD_TIMEOUT_SECONDS)

        total_keys = session.execute(
            select(func.count()).select_from(ProspectKey).where(ProspectKey.org_id == org_id)
        ).scalar_one()
        active = session.execute(
            select(func.count())
            .select_from(ProspectKey)
            .where(ProspectKey.org_id == org_id, ProspectKey.is_active.is_(True))
        ).scalar_one()
        # winner wrote 3 keys (uscc, normalised name, phone hash); the loser's
        # transaction rolled back to its savepoint and wrote nothing.
        assert total_keys == 3, f"expected 3 key rows, got {total_keys}"
        assert active == 3
        assert len([r for r in results if getattr(r, "status", None) == "accepted"]) == 1
        # both reports exist, one accepted one rejected
        statuses = dict(
            session.execute(select(Report.id, Report.status)).all()
        )
        assert sorted(statuses.values()) == ["accepted", "rejected"]
    finally:
        session.close()

@pytest.mark.acceptance
def test_blocked_insert_is_converted_to_duplicate(
    session_factory: sessionmaker[Session],
    settings: Settings,
    org_id: uuid.UUID,
    site_id: uuid.UUID,
    clock,
) -> None:
    """Both filings pass the pre-check; the database blocks the second INSERT.

    This is the case the pre-check alone cannot handle: the winner holds the
    index entry uncommitted, so the loser reaches its INSERT, blocks, and after
    the winner commits receives the unique violation that the service turns into
    ``rejected_duplicate``.
    """
    import time

    seed_session = session_factory()
    filer_a = make_filer(seed_session, org_id=org_id, site_id=site_id, name="渠道甲")
    filer_b = make_filer(seed_session, org_id=org_id, site_id=site_id, name="渠道乙")
    first = make_report(
        seed_session, org_id=org_id, site_id=site_id, filer=filer_a, settings=settings,
        enterprise_name="杭州阻塞验证有限公司", uscc="91330100BLOCK01K", phone="13500000001",
    )
    second = make_report(
        seed_session, org_id=org_id, site_id=site_id, filer=filer_b, settings=settings,
        enterprise_name="杭州阻塞验证有限公司", uscc="91330100BLOCK01K", phone="13500000002",
    )
    seed_session.commit()
    seed_session.close()

    winner_session = session_factory()
    try:
        winner = decide_attribution(
            winner_session, first.id, now=clock(), settings=settings,
            lead_directory=StubLeadDirectory(), org_id=org_id,
        )
        assert winner.status == "accepted"
        # Deliberately not committed yet: the keys stay invisible to the other
        # transaction but their index entries are already reserved.

        result: list = [None]
        started = threading.Event()

        def loser() -> None:
            session = session_factory()
            try:
                started.set()
                result[0] = decide_attribution(
                    session, second.id, now=clock(), settings=settings,
                    lead_directory=StubLeadDirectory(), org_id=org_id,
                )
                session.commit()
            except Exception as exc:  # pragma: no cover - reported below
                session.rollback()
                result[0] = exc
            finally:
                session.close()

        thread = threading.Thread(target=loser)
        thread.start()
        started.wait(timeout=10)
        # The loser is blocked on the unique index while the winner is open.
        time.sleep(1.0)
        assert thread.is_alive(), "the second decision did not block on the unique index"

        winner_session.commit()
        thread.join(timeout=THREAD_TIMEOUT_SECONDS)
        assert not thread.is_alive()
        assert not isinstance(result[0], BaseException), repr(result[0])
        assert result[0].status == "rejected"
        assert result[0].reason_code == "rejected_duplicate"
        assert result[0].first_reported_at == winner.first_reported_at

        check = session_factory()
        try:
            assert active_keys(check, org_id=org_id, key_type="uscc", key_value="91330100BLOCK01K") == 1
        finally:
            check.close()
    finally:
        winner_session.rollback()
        winner_session.close()