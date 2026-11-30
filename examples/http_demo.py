"""End-to-end walkthrough of the attribution API against DATABASE_URL.

    docker compose up -d db
    alembic upgrade head
    python examples/http_demo.py

It uses FastAPI's TestClient, so it exercises exactly the routes and status
codes documented in README without starting a server.  Every identifier is
generated per run and all data is fictional.
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from refattr.api.main import create_app
from refattr.config import Settings


def main() -> None:
    settings = Settings.from_env()
    app = create_app(settings)
    now = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
    app.state.clock = lambda: now

    org_id, site_id, actor_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    # Unique per run so the walkthrough can be repeated against the same database.
    suffix = uuid.uuid4().hex[:6].upper()
    headers = {
        "X-Org-Id": str(org_id),
        "X-Site-Id": str(site_id),
        "X-Actor-Id": str(actor_id),
        "X-Permissions": (
            "ref.report.create,ref.report.read,ref.report.decide,"
            "ref.report.extend,ref.task.run,ref.rule.manage"
        ),
    }

    with TestClient(app, headers=headers) as client:
        filer = client.post(
            "/filers", json={"filer_kind": "channel", "name": "示例渠道"}
        ).json()
        payload = {
            "filer_id": filer["id"],
            "enterprise_name": f"示例科技有限公司{suffix}",
            "uscc": f"91330100DEMO{suffix}K",
            "contact_phone": "13800000000",
            "contact_name": "示例联系人",
        }
        first = client.post("/reports", json=payload).json()
        accepted = client.post(f"/reports/{first['id']}/decide")
        print("first decide :", accepted.status_code, json.dumps(accepted.json(), ensure_ascii=False))

        second = client.post(
            "/reports",
            json={**payload, "filer_id": filer["id"], "contact_phone": "13800000001"},
        ).json()
        duplicate = client.post(f"/reports/{second['id']}/decide")
        print(
            "duplicate    :",
            duplicate.status_code,
            json.dumps(duplicate.json(), ensure_ascii=False),
        )

        extended = client.post(
            f"/reports/{first['id']}/extend-protection",
            json={"has_signing_progress": True, "note": "进入合同评审"},
        )
        print("extension    :", extended.status_code, json.dumps(extended.json(), ensure_ascii=False))

        now = now + timedelta(days=121)
        expired = client.post("/tasks/expire-protection")
        print("expiry task  :", expired.status_code, json.dumps(expired.json(), ensure_ascii=False))

        third = client.post(
            "/reports",
            json={**payload, "filer_id": filer["id"], "contact_phone": "13800000002"},
        ).json()
        after = client.post(f"/reports/{third['id']}/decide")
        print("after expiry :", after.status_code, json.dumps(after.json(), ensure_ascii=False))


if __name__ == "__main__":
    os.environ.setdefault("DATABASE_URL", Settings().database_url)
    main()
