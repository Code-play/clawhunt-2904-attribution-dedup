"""Daily protection-expiry task.

Run it from cron / a scheduler / the platform job runner:

    refattr-expire --org-id <uuid>                  # uses DATABASE_URL
    python -m refattr.tasks.expire_protection --now 2026-12-01T00:00:00Z

The task is idempotent; running it twice in a day performs no second transition.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime, timezone

from ..config import Settings
from ..db import make_engine, make_session_factory
from ..services import expire_due_reports


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Expire protection windows that ended")
    parser.add_argument("--database-url", default=None, help="overrides DATABASE_URL")
    parser.add_argument(
        "--now",
        default=None,
        help="ISO-8601 instant used as the task clock (default: current UTC time)",
    )
    parser.add_argument("--org-id", default=None, help="limit the sweep to one tenant")
    parser.add_argument("--limit", type=int, default=500)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    settings = Settings.from_env()
    database_url = args.database_url or settings.database_url
    now = (
        datetime.fromisoformat(args.now.replace("Z", "+00:00"))
        if args.now
        else datetime.now(timezone.utc)
    )
    org_id = uuid.UUID(args.org_id) if args.org_id else None

    engine = make_engine(database_url)
    factory = make_session_factory(engine)
    session = factory()
    try:
        result = expire_due_reports(session, now=now, org_id=org_id, limit=args.limit)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
        engine.dispose()

    print(
        json.dumps(
            {
                "ok": True,
                "now": now.isoformat(),
                "expired": len(result.expired_reports),
                "released_keys": result.released_keys,
                "expired_report_ids": [str(r) for r in result.expired_reports],
            }
        )
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - CLI entry
    sys.exit(main())
