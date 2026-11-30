"""Print the DDL guarantees this ticket depends on.

    python scripts/check_schema.py

Reads the live PostgreSQL catalogue (no ORM), so the output is the actual DDL of
the connected database. Exit code 0 means every expected object is present.
"""

from __future__ import annotations

import json
import os
import sys

from sqlalchemy import text

from refattr.config import Settings
from refattr.db import make_engine

EXPECTED_INDEXES = ("ux_ref_prospect_key_active",)
EXPECTED_CONSTRAINTS = (
    "ck_ref_report_status_valid",
    "ck_ref_report_reason_code_valid",
    "ck_ref_report_accepted_has_protection",
    "ck_ref_report_lead_lookup_status_valid",
    "fk_ref_report_filer_id",
    "fk_ref_report_rule_version_id",
    "fk_ref_prospect_key_report_id",
)


def main() -> int:
    settings = Settings.from_env()
    engine = make_engine(settings.database_url)
    missing: list[str] = []
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        indexes = {
            row[0]: row[1]
            for row in conn.execute(
                text(
                    "SELECT indexname, indexdef FROM pg_indexes "
                    "WHERE schemaname = 'public' AND indexname = ANY(:names)"
                ),
                {"names": list(EXPECTED_INDEXES)},
            )
        }
        constraints = {
            row[0]
            for row in conn.execute(
                text(
                    "SELECT conname FROM pg_constraint WHERE conname = ANY(:names)"
                ),
                {"names": list(EXPECTED_CONSTRAINTS)},
            )
        }
    for name in EXPECTED_INDEXES:
        if name not in indexes:
            missing.append(f"index {name}")
    for name in EXPECTED_CONSTRAINTS:
        if name not in constraints:
            missing.append(f"constraint {name}")

    print(
        json.dumps(
            {
                "database_url_host": settings.database_url.split("@")[-1],
                "alembic_version": version,
                "indexes": indexes,
                "constraints_present": sorted(constraints),
                "missing": missing,
            },
            indent=2,
        )
    )
    if version != "0001":
        missing.append(f"alembic_version {version} != 0001")
    return 0 if not missing else 1


if __name__ == "__main__":  # pragma: no cover - CLI entry
    sys.exit(main())
