# S6-REF-006 首次报备归属判定 · 交付说明

仓库：https://github.com/Code-play/clawhunt-2904-attribution-dedup

## 一、交付内容与验收条款的对应

本交付实现了「以首次报备为准」的归属判定服务，以及与之配套的事务、规则版本、保护期与到期处理。

| 验收条款 | 实现位置 | 可复跑证据 |
| --- | --- | --- |
| 1. 两个报备方同时提交同一企业，20 轮并发测试每轮只有一单 accepted | `refattr/services/attribution.py` 的 `decide_attribution`：同一事务内写入全部 `prospect_keys`，由部分唯一索引 `ux_ref_prospect_key_active` 仲裁；冲突方捕获唯一约束错误转 `rejected_duplicate` | `pytest tests/test_acceptance_concurrency.py`：20 轮每轮 1 accepted + 1 rejected_duplicate，并断言数据库中该企业 `is_active` 键数恒为 1、accepted 记录恒为 1；另有阻塞用例证明败方的 INSERT 确实被索引阻塞、胜方提交后转为重复 |
| 2. 首单到期后，另一报备方对同一企业的新报备被接受（有测试） | `refattr/services/protection.py` 的 `expire_due_reports`：把 accepted 且 `protection_until <= now` 的报备置 expired，并在同一事务内释放其全部 keys | `pytest tests/test_acceptance_expiry.py`：到期后 keys 释放、状态 expired，新报备报 accepted，`protection_until` 重新按锁定规则版本计算；任务重复执行幂等 |
| 3. 存量客户、自荐、信息不全、重复四类拒绝各有测试且 reason code 正确 | `decide_attribution` 的四个分支与 `refattr/enums.py` 的 reason code 表 | `pytest tests/test_acceptance_rejections.py`：存量客户（在籍 / 12 个月内退会 / 60 天内跟进）、自荐（`rejected_invalid` + `SELF_REFERRAL`）、信息不全（`INCOMPLETE_INFO`）、重复（`rejected_duplicate`）逐条断言 |
| 4. 重复拒绝的返回不含首单报备方身份信息（有测试） | 判定返回对象只含 9 个白名单字段；HTTP 层重复拒绝只返回 `error / message / first_reported_at`；手机号只存 HMAC 哈希与掩码 | `pytest tests/test_acceptance_privacy.py`：字段集合精确比对，序列化结果对首报方名称、联系人、手机号、身份证号式标识做黑名单断言 |

## 二、代码结构

```
refattr/
  api/            FastAPI 路由、请求模型、租户头与权限
  services/       attribution.py（归属判定）protection.py（到期与延长）rule_versions.py（规则版本）
  leads/          S2-CRM 线索库端口 + 本地桩适配器
  models/         SQLAlchemy 2 模型（含公共审计字段 mixin）
  normalize.py    企业名归一化、USCC 归一化、手机号 HMAC
  enums.py        status / reason_code / key_type 等受控词表
  tasks/          每日到期任务 CLI
migrations/       Alembic 迁移 0001（建表、约束、部分唯一索引）
tests/            39 个用例：20 轮并发、到期、四类拒绝、隐私、反例、API、DDL 断言
scripts/          check_schema.py（从 pg_indexes 读实际索引定义）
examples/         http_demo.py（accept → duplicate → extension → expiry → 再报备）
```

## 三、跑法

```bash
docker compose up -d db                 # PostgreSQL 16，127.0.0.1:55434
export DATABASE_URL=postgresql+psycopg://refattr:refattr_local_dev@127.0.0.1:55434/refattr
pip install -e ".[dev]"
alembic upgrade head
pytest                                   # 39 passed
python scripts/check_schema.py           # 打印实际 DDL：部分唯一索引与 7 条约束
python examples/http_demo.py             # 端到端演示
refattr-expire --now 2026-12-01T00:00:00Z   # 每日到期任务（可指定时点重放）
```

`alembic downgrade base && alembic upgrade head` 往返通过（两次退出码 0），`alembic check` 无漂移。

## 四、关键实现说明

1. 事务与并发：判定全程在调用方的事务内完成；先按 uscc、归一化企业名、手机号哈希查 active keys，再在同一事务写入全部 keys。部分唯一索引（`WHERE is_active AND deleted_at IS NULL`）是并发下的唯一仲裁点，服务层只负责把唯一约束冲突转成 `rejected_duplicate`。keys 的写入顺序固定，两个并发事务不会互相死锁。
2. 规则版本锁定：受理时取该租户当时生效的 `ref_rule_version` 行并把它记在报备单上；`protection_until = 受理时间 + 该版本 protection_days`（默认 90）。之后发布新版本不会移动已受理的保护期，延长天数也从锁定版本读取（用例中验证了 30→45 的差异）。版本行另带 `reward_rule_ref` 字段记录该归属规则版本对应的公开奖励规则版本，使「与公开奖励规则一致」在每单上可追溯。
3. 延长：`POST /reports/{id}/extend-protection`，要求 `has_signing_progress=true`，每单仅一次，按锁定版本 `extension_days`（默认 30）顺延，并写入 `ref_protection_extension` 审计行。
4. 到期：`expire_due_reports` 只处理 accepted、窗口已过、未转化的报备，置 expired 并释放 keys；已 expired 不再处理，重复执行零变更。
5. 保护期与转化：`converted_at` 非空的报备不参与到期，避免已转化客户被释放后重复分配。
6. 隐私：手机号只以 HMAC-SHA256（`REF_PHONE_HASH_SALT`）与掩码形式落库；重复拒绝的响应体只有错误码、固定文案与首次报备时间，不含首报方任何标识。

## 五、接口契约

| 方法 | 路径 | 结果 |
| --- | --- | --- |
| POST | `/reports` | 201，报备单进入 submitted |
| POST | `/reports/{id}/decide` | 200 accepted；422 `rejected_invalid` / `rejected_existing_customer`；409 `rejected_duplicate`（仅返回 `first_reported_at`） |
| GET | `/reports/{id}` | 报备单与判定结果 |
| POST | `/reports/{id}/extend-protection` | 200 延长结果；409 `PROTECTION_EXTENSION_REFUSED`（`NO_SIGNING_PROGRESS` / `EXTENSION_ALREADY_USED` / `PROTECTION_EXPIRED` / `REPORT_NOT_ACCEPTED`） |
| POST | `/tasks/expire-protection` | 200 `{expired, released_keys, expired_report_ids}` |
| POST | `/rule-versions` | 201 新规则版本（上一版本退役） |

所有路由要求 `X-Org-Id`、`X-Site-Id` 租户头，`X-Permissions` 按路由校验（`ref.report.create|read|decide|extend`、`ref.task.run`、`ref.rule.manage`），跨租户读/判定返回 404。

## 六、与 S2-CRM 的对接点

`refattr/leads/LeadDirectory.lookup(session, org_id, uscc, name_norm)` 是唯一对接面。当前 `StubLeadDirectory` 读本地 `ref_lead_stub` 表（字段：`is_member`、`member_since`、`churned_at`、`last_follow_up_at`、`owner_staff_id`），使存量客户三条规则可在没有 CRM 的环境下完整跑通。接入真实 CRM 时替换该适配器即可，服务层无需改动；CRM 不可用时 `UnavailableLeadDirectory` 返回 degraded，报备单会记录 `lead_lookup_status=degraded` 而不是静默当作新客户。

## 七、边界与假设（已在 README 第 10 节展开）

- 条款只要求「USCC 与完整企业名至少一项 + 联系人手机号」，因此未额外发明 USCC 校验位或手机号格式校验；归一化只做 NFKC、去标点空白、大小写折叠。
- 「12 个月内退会」「60 天内跟进」按判定时刻的日历月/天计算。
- 409/422 的 HTTP 映射是本交付定义的契约（工单只规定 reason code，未规定状态码）。
- 规则版本按租户维护；新租户首次判定时自动落版本 1（90/30），并在同一事务内完成。

## 八、限制

- 线索库为本地桩，未与真实 S2-CRM 联调（工单允许）。
- 未包含前端与运营后台界面，本单范围为服务、任务、接口与测试。
- 测试要求可连 PostgreSQL 16（`docker compose up -d db`）；未提供 SQLite 兼容路径，因为部分唯一索引与行锁是验收条款的核心机制。
