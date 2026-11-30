# S6-REF-006 - First-filing attribution: duplicate check, concurrency guard, protection window

Referral/channel module of the member-space platform. The service decides whether a
filing (报备) is the first valid filing for an enterprise, under "以首次报备为准",
and keeps that decision for the protection window.

Stack: Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16. No
third-party service, no outbound network call.

## 1. What this repository delivers

| Ticket deliverable | Location |
|---|---|
| Attribution service `decide_attribution(report_id)` | `refattr/services/attribution.py` |
| Protection-window expiry task | `refattr/services/protection.py::expire_due_reports`, CLI `refattr/tasks/expire_protection.py` |
| Protection extension endpoint (one 30-day extension) | `refattr/services/protection.py::extend_protection`, route in `refattr/api/routes.py` |
| Reason-code list | `refattr/enums.py::ReasonCode` / `InvalidReason` (and README section 5) |
| Test set including the 20-round concurrency test | `tests/test_acceptance_concurrency.py` plus the other `tests/test_*.py` |
| README (fields, enums, index, run and test methods, integration point) | this file |
| Clause -> command -> measured record | `VERIFICATION.md` |

## 2. Quick start

```bash
docker compose up -d db                  # PostgreSQL 16 on 127.0.0.1:55434
export DATABASE_URL=postgresql+psycopg://refattr:refattr_local_dev@127.0.0.1:55434/refattr
cp .env.example .env                     # optional; the defaults match docker compose

python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

alembic upgrade head                      # applies 0001
pytest                                    # 39 tests, one session against the real PostgreSQL
python examples/http_demo.py              # optional: walks accept / duplicate / extension / expiry
```

Run the API:

```bash
DATABASE_URL=... uvicorn refattr.api.main:app --port 8098
```

The expiry task (cron or the platform scheduler, daily):

```bash
DATABASE_URL=... refattr-expire            # or: python -m refattr.tasks.expire_protection
DATABASE_URL=... refattr-expire --now 2026-12-03T00:00:00Z --org-id <uuid>
```

`--now` exists so the task can be replayed for a specific instant; the default is
the current UTC time.

## 3. Decision flow (ticket scope, in the ticket's order)

`decide_attribution(session, report_id, now=..., settings=..., lead_directory=...)`
opens with `SELECT ... FOR UPDATE` on the report row, then:

1. **Basic validation** - at least one of USCC / full enterprise name, and a
   contact phone; otherwise `rejected_invalid` with `reason=INCOMPLETE_INFO`.
   A channel that is paused/terminated or a referrer that is disabled cannot
   file (`rejected_invalid` / `FILER_INACTIVE`; unknown filer `FILER_UNKNOWN`).
   A filing whose enterprise USCC equals the filer's own USCC is a self-referral:
   `rejected_invalid` with `reason=SELF_REFERRAL`.
2. **Existing customer** - the lead-directory port answers with the S2-CRM
   fields; an active member, a member who churned within 12 months, or a lead
   with a staff follow-up within 60 days is `rejected_existing_customer`.
3. **Duplicate** - if any of `uscc`, normalised enterprise name or phone hash
   hits an *active* `ref_prospect_key` row the filing is `rejected_duplicate`;
   the answer carries `first_reported_at` and nothing about the first filer.
4. **Reservation** - all available keys are inserted in the same transaction.
   The partial unique index decides which of two concurrent filings wins; the
   loser's `IntegrityError` is converted to `rejected_duplicate`.
5. **Acceptance** - `status=accepted`, the effective `ref_rule_version` row is
   locked on the report, `first_reported_at=now` and
   `protection_until=now + version.protection_days` (default 90).

Steps 1-3 and the rejection writes happen in the caller's transaction; nothing
is committed by the service itself, so an API request is one atomic decision.

## 4. Data model

All business tables carry `id(UUID)`, `org_id`, `site_id`, `created_at`,
`created_by`, `updated_at`, `deleted_at` (soft delete).

### `ref_report` - one filing

| Column | Type | Notes |
|---|---|---|
| `filer_id` | UUID -> `ref_filer.id` | who files |
| `enterprise_name` / `enterprise_name_norm` | varchar(256) | original / comparison form (NFKC, punctuation and whitespace removed, lower-cased) |
| `uscc` | varchar(32) null | unified social credit code, upper-case |
| `contact_phone_hash` | varchar(64) null | HMAC-SHA256 of the dialled digits; the plaintext is never stored |
| `contact_phone_masked` | varchar(32) null | `138****8000`, for staff display only |
| `status` | varchar(16) | `submitted` / `accepted` / `rejected` / `expired` |
| `reason_code` | varchar(32) null | `rejected_invalid` / `rejected_existing_customer` / `rejected_duplicate` |
| `reason` | varchar(64) null | sub-reason, e.g. `SELF_REFERRAL` |
| `lead_lookup_status` | varchar(16) null | `ok` / `not_found` / `degraded` |
| `decided_at`, `first_reported_at`, `protection_until` | timestamptz | decision and window |
| `rule_version_id` | UUID -> `ref_rule_version.id` | the version locked at acceptance |
| `extension_count` | int | 0 or 1 (the single 30-day extension) |
| `converted_at` | timestamptz null | set when the lead converts; a converted report is never expired |

Check constraints: status vocabulary; reason-code vocabulary; lead-lookup
vocabulary; and `status <> 'accepted' OR (first_reported_at, protection_until,
rule_version_id are all set)` - an accepted row without a locked version and a
window is impossible at the database level.

### `ref_prospect_key` - the dedup keys held by an accepted filing

| Column | Type | Notes |
|---|---|---|
| `report_id` | UUID -> `ref_report.id` | owner |
| `key_type` | varchar(24) | `uscc` / `enterprise_name` / `phone_hash` |
| `key_value` | varchar(256) | normalised value |
| `is_active` | boolean | false once released by expiry or a soft delete |
| `released_at` | timestamptz null | when it was released |

Index (the concurrency guarantee):

```sql
CREATE UNIQUE INDEX ux_ref_prospect_key_active
    ON ref_prospect_key (org_id, key_type, key_value)
    WHERE is_active AND deleted_at IS NULL;
```

### `ref_rule_version` - rule versions per tenant

`version_no`, `protection_days` (default 90), `extension_days` (default 30),
`effective_from`, `retired_at`, `reward_rule_ref` (the published reward-rule
version this attribution version is aligned with, filled by the operator),
unique `(org_id, version_no)`. A tenant with no version yet gets version 1 with
the deployment defaults on first use, written in the same transaction as the
acceptance. Because the accepted report locks this row, "与公开奖励规则一致" is
auditable per decision instead of depending on whichever rules are current later.

### `ref_filer` - channel partners and referrers

`filer_kind` (`channel` / `referrer`), `name`, `uscc` (used for the
self-referral check), `status` (`active` / `paused` / `terminated` /
`disabled`).

### `ref_protection_extension` - the extension audit row

`report_id`, `actor_id` (staff account from the surrounding CRM, no FK),
`days`, `from_until`, `to_until`, `note`; one row per extension.

### `ref_lead_stub` - local stand-in for the S2-CRM lead directory

`uscc`, `enterprise_name`, `enterprise_name_norm`, `is_member`,
`member_since`, `churned_at`, `last_follow_up_at`, `owner_staff_id`. This table
exists only so the existing-customer rules are executable without S2-CRM.

## 5. Reason codes

| `reason_code` | `reason` | HTTP | Meaning |
|---|---|---|---|
| `rejected_invalid` | `INCOMPLETE_INFO` | 422 | no USCC and no usable name, or no contact phone |
| `rejected_invalid` | `SELF_REFERRAL` | 422 | the filing enterprise is the filer itself |
| `rejected_invalid` | `FILER_INACTIVE` | 422 | channel paused/terminated or referrer disabled |
| `rejected_invalid` | `FILER_UNKNOWN` | 422 | the filer id does not exist |
| `rejected_existing_customer` | - | 422 | member, member churned within 12 months, or follow-up within 60 days |
| `rejected_duplicate` | - | 409 | an active first filing already holds one of the keys; body carries `first_reported_at` only |

Extension refusals use `error=PROTECTION_EXTENSION_REFUSED` with
`reason` in `REPORT_NOT_ACCEPTED` / `PROTECTION_EXPIRED` /
`EXTENSION_ALREADY_USED` / `NO_SIGNING_PROGRESS`.

## 6. Concurrency: why one and only one filing wins

Two filings for the same enterprise pass their pre-checks simultaneously, so
both reach the insert. PostgreSQL serialises the two `INSERT`s on the unique
index entry: the first commits, the second receives `unique_violation`. The
service catches it, rolls back to its savepoint (no half-written keys), re-reads
the active key, and records `rejected_duplicate` with the winner's first filing
time. `tests/test_acceptance_concurrency.py` proves this twice:

* `test_twenty_rounds_single_accept` - 20 rounds, two threads, one accepted and
  one `rejected_duplicate` per round, asserted against the database
  (`count(active uscc key) = 1`, `count(accepted) = 1`);
* `test_blocked_insert_is_converted_to_duplicate` - the winner stays
  uncommitted, so the loser's pre-check cannot see it; the test asserts the
  loser really blocks on the index and is converted after the winner commits.

The keys are always inserted in the same order (`uscc`, name, phone hash), so
two concurrent filings cannot deadlock each other.

## 7. Protection window, extension and expiry

* `protection_until = accepted_at + protection_days` of the *locked* version.
  A later rule version does not move an accepted window
  (`test_locked_rule_version_drives_the_window`).
* One extension per report: `POST /reports/{id}/extend-protection` with
  `has_signing_progress=true` adds the locked version's `extension_days`
  (default 30) to the current window and writes an audit row. A second attempt
  is `409 EXTENSION_ALREADY_USED`; extending an accepted report whose window
  already ended is `409 PROTECTION_EXPIRED`.
* The daily task selects `accepted` reports with `protection_until <= now` and
  `converted_at IS NULL`, sets them to `expired` and releases their keys
  (`is_active=false`, `released_at=now`) in one transaction. It is idempotent:
  only `accepted` rows are selected, so a re-run performs nothing. After that
  the next filing for the enterprise is the first valid one.

## 8. HTTP API

All routes require `X-Org-Id`, `X-Site-Id`; `X-Permissions` is a comma-separated
list checked per route (`ref.report.create|read|decide|extend`, `ref.task.run`,
`ref.rule.manage`).

| Method | Path | Result |
|---|---|---|
| GET | `/health` | `{"status":"ok"}` |
| POST | `/filers` | 201 filer |
| POST | `/reports` | 201 filing in `submitted` state |
| POST | `/reports/{id}/decide` | 200 accepted / 422 invalid or existing customer / 409 duplicate |
| GET | `/reports/{id}` | 200 report + decision fields |
| POST | `/reports/{id}/extend-protection` | 200 extension / 409 refusal |
| POST | `/tasks/expire-protection` | 200 `{expired, released_keys, expired_report_ids}` |
| POST | `/rule-versions` | 201 new rule version (retires the previous one) |

Duplicate response body (no first-filer identity, only the first filing time):

```json
{"error": "rejected_duplicate",
 "message": "This enterprise already has an active first filing.",
 "first_reported_at": "2026-12-01T09:00:00+00:00"}
```

## 9. Integration point with S2-CRM

`refattr/leads/LeadDirectory` is the port; `StubLeadDirectory` reads
`ref_lead_stub` so the rules run without the CRM. To integrate, implement the
same `lookup(session, *, org_id, uscc, name_norm) -> LeadLookup` against the CRM
client and return `is_member`, `churned_at`, `last_follow_up_at`.

* Field mapping used by the rules: `is_member` <- membership status;
  `churned_at` <- membership end date; `last_follow_up_at` <- latest staff
  follow-up on the lead; `uscc` / `enterprise_name_norm` <- lead identity.
* `UnavailableLeadDirectory` reports `degraded` instead of pretending the lead
  is new; the report row records `lead_lookup_status=degraded` and the filing
  continues (the ticket allows the dependency to be stubbed). A deployment that
  prefers fail-closed can swap that adapter for one raising an error.

## 10. Documented decisions and assumptions

* The ticket requires "USCC or full enterprise name, **and** a contact phone";
  phone presence means a non-empty dialled number. No phone format validation
  and no USCC check-digit validation are invented - the ticket does not ask for
  them, and a malformed value is normalised and used as-is for dedup.
* "12 个月内退会" and "60 天内跟进" are evaluated as calendar months / days
  against the decision instant (`now`), not against the row's `created_at`.
* A rejected filing keeps its own data only; the first filing's identity is
  never copied into the duplicate row or response.
* Rule versions are per tenant so a platform operator can change the window
  without touching deployments; the report locks one row.
* `contact_phone_hash` uses HMAC-SHA256 with `REF_PHONE_HASH_SALT`. Rotating the
  salt changes future keys only; keys are per-tenant values in `key_value`.

## 11. Privacy and data use

Only fictional test data is used. No real person or company data appears in
this repository, and the deliverable contains no customer name. The plaintext
phone number is never persisted; only its keyed hash and a masked display form
are stored, so no response or database dump can reconstruct the number.
