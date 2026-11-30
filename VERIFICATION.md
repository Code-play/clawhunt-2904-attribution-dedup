# Verification record - S6-REF-006

Clause -> command -> expected -> measured. Every row was executed against a real
PostgreSQL 16 instance (`postgres:16-alpine`, container `clawhunt-2904-db`,
`127.0.0.1:55434`), Python 3.13 in the project venv, on 2026-11-30.

Reproduce:

```bash
docker compose up -d db
export DATABASE_URL=postgresql+psycopg://refattr:refattr_local_dev@127.0.0.1:55434/refattr
pip install -e ".[dev]"
alembic upgrade head
pytest
```

## Acceptance clause 1

> When two filers submit the same enterprise simultaneously, only one filing is
> accepted in each of the 20 rounds of concurrency testing

| Item | Value |
|---|---|
| Command | `pytest tests/test_acceptance_concurrency.py` |
| Expected | 20 rounds, each with exactly one `accepted` and one `rejected_duplicate`; database holds one active key and one accepted report per enterprise; plus a second test where the loser provably blocks on the unique index |
| Measured | `3 passed` (tests: `test_twenty_rounds_single_accept`, `test_loser_key_is_not_persisted`, `test_blocked_insert_is_converted_to_duplicate`) |
| Assertions | per round `len(accepted) == 1`, `len(rejected_duplicate) == 1`, `count(active uscc key) == 1`, `count(accepted reports for the uscc) == 1`, loser's `first_reported_at` equals the winner's; the blocked-insert test asserts the second thread is still alive while the winner is uncommitted, then that it converts to `rejected_duplicate` after the winner commits |

## Acceptance clause 2

> After the first filing expires, a new filing by another filer for the same
> enterprise is accepted (tested)

| Item | Value |
|---|---|
| Command | `pytest tests/test_acceptance_expiry.py` |
| Expected | daily task moves the accepted report to `expired` and releases its three keys; a new filing by a different filer for the same enterprise is then `accepted` with a fresh window; task is idempotent; extension keeps the window open |
| Measured | `4 passed` |
| Assertions | `expire_due_reports(now=accepted+91d)` returns `expired_reports=[first]`, `released_keys=3`, report status `expired`, active keys `0`; the second filing is `accepted` with `protection_until = now + 90d`; second run of the task returns `expired_reports=[]`, `released_keys=0` |

## Acceptance clause 3

> Each of the four rejection types - existing customer, self-referral,
> incomplete information, and duplicate - has a test with the correct reason code

| Item | Value |
|---|---|
| Command | `pytest tests/test_acceptance_rejections.py` |
| Expected | four tests, each asserting the exact `reason_code` (and `reason` where the ticket names one) |
| Measured | `4 passed` |
| Assertions | existing customer (active member / churned 3 months ago / follow-up 10 days ago) -> `rejected_existing_customer`; self-referral -> `rejected_invalid` + `reason=SELF_REFERRAL`; incomplete (no name and no USCC; no phone) -> `rejected_invalid` + `reason=INCOMPLETE_INFO`; duplicate -> `rejected_duplicate` |

HTTP mapping is covered separately:

```
$ pytest tests/test_api.py
8 passed
```

`test_duplicate_is_409_and_invalid_is_422` asserts `409` for
`rejected_duplicate` and `422` for `rejected_invalid` with
`reason=INCOMPLETE_INFO`.

## Acceptance clause 4

> The response for a duplicate rejection does not include the identity
> information of the first filer (tested)

| Item | Value |
|---|---|
| Command | `pytest tests/test_acceptance_privacy.py` |
| Expected | the duplicate decision object exposes only the allowed fields; neither the object nor the HTTP body contains the first filer's name, contact, phone or filer id; the body carries only `error`, `message`, `first_reported_at` |
| Measured | `2 passed` |
| Assertions | `dataclasses.fields(decision)` equals the 9 allowed names; `detail == {}`; JSON serialisation contains none of `渠道甲`, `王五`, `13800001111`, `91330100PRIV01K`, `first_filer`; API body key set equals `{error, message, first_reported_at}` |

## Supporting evidence

### 1. Migration round trip and schema drift

```
$ alembic downgrade base
INFO  [alembic.runtime.migration] Running downgrade 0001 -> , attribution base
(exit 0)

$ alembic upgrade head
INFO  [alembic.runtime.migration] Running upgrade  -> 0001, attribution base
(exit 0)

$ alembic check
No new upgrade operations detected.
(exit 0)

$ alembic current
0001 (head)
```

### 2. The DDL guarantee (read from `pg_indexes`, not from the model)

```
$ python scripts/check_schema.py
{
  "alembic_version": "0001",
  "indexes": {
    "ux_ref_prospect_key_active": "CREATE UNIQUE INDEX ux_ref_prospect_key_active ON public.ref_prospect_key USING btree (org_id, key_type, key_value) WHERE (is_active AND (deleted_at IS NULL))"
  },
  "constraints_present": [
    "ck_ref_report_accepted_has_protection",
    "ck_ref_report_lead_lookup_status_valid",
    "ck_ref_report_reason_code_valid",
    "ck_ref_report_status_valid",
    "fk_ref_prospect_key_report_id",
    "fk_ref_report_filer_id",
    "fk_ref_report_rule_version_id"
  ],
  "missing": []
}
(exit 0)
```

All seven expected constraints are present and `missing` is empty.

`tests/test_migration_ddl.py` (7 passed) additionally proves the constraint by
trying to violate it: two active keys for the same `(org_id, key_type,
key_value)` raise `IntegrityError`, an invalid `status` raises, `accepted`
without a locked version and window raises, and a key with an unknown
`report_id` raises.

### 3. Whole suite, one session against PostgreSQL

```
$ pytest
39 passed in 12.60s
```

Breakdown: concurrency 3, expiry 4, rejections 4, privacy 2, counterexamples 11,
API 8, DDL 7.

### 4. Daily expiry task as a CLI (real elapsed window)

```
$ python -m refattr.tasks.expire_protection --now 2026-12-01T00:00:00Z
{"ok": true, "now": "2026-12-01T00:00:00+00:00", "expired": 1, "released_keys": 3, "expired_report_ids": ["a9c02aab-896c-4e2c-88e1-60a4ec158325"]}

$ python -m refattr.tasks.expire_protection --now 2026-12-01T00:00:00Z
{"ok": true, "now": "2026-12-01T00:00:00+00:00", "expired": 0, "released_keys": 0, "expired_report_ids": []}
```

### 5. End-to-end HTTP walkthrough

```
$ python examples/http_demo.py
first decide : 200 {"report_id": "a4f3a170-b65a-4acb-8575-acaffc70a110", "status": "accepted", "reason_code": null, "reason": null, "first_reported_at": "2026-12-01T09:00:00Z", "protection_until": "2027-03-01T09:00:00Z", "rule_version_no": 1}
duplicate    : 409 {"error": "rejected_duplicate", "message": "This enterprise already has an active first filing.", "first_reported_at": "2026-12-01T09:00:00+00:00"}
extension    : 200 {"report_id": "a4f3a170-b65a-4acb-8575-acaffc70a110", "protection_until": "2027-03-31T09:00:00Z", "extension_count": 1, "days": 30}
expiry task  : 200 {"expired": 1, "released_keys": 3, "expired_report_ids": ["a4f3a170-b65a-4acb-8575-acaffc70a110"]}
after expiry : 200 {"report_id": "4ab90ed2-288e-4ec7-bf00-78d2e4b1b055", "status": "accepted", "reason_code": null, "reason": null, "first_reported_at": "2027-04-01T09:00:00Z", "protection_until": "2027-06-30T09:00:00Z", "rule_version_no": 1}
```

### 6. Boundary cases (11 passing tests)

`tests/test_counterexamples.py` covers: paused/terminated/disabled filer,
phone-hash-only duplicate, normalised-name duplicate across full-width
punctuation, idempotent second decide with no extra key writes, existing
customer winning over duplicate, degraded lead directory recorded on the report,
extension refusals (`NO_SIGNING_PROGRESS`, `EXTENSION_ALREADY_USED`,
`PROTECTION_EXPIRED`), expiry scope (only accepted and unconverted), and
soft-deleted keys no longer matching.

## Limitations and integration notes

* The S2-CRM lead directory is exercised through the local stub table and the
  `LeadDirectory` port; a live CRM is not called (the ticket allows the stub).
  `UnavailableLeadDirectory` records `lead_lookup_status=degraded` rather than
  silently treating a lead as new.
* HTTP status codes (409 for duplicate, 422 for the other rejections) are this
  delivery's contract; the ticket specifies the reason codes but not the status
  codes.
* Phone presence and identity normalisation follow the documented rules in
  README section 10; no format validation beyond that is invented.
