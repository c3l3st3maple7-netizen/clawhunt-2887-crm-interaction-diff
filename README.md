# 【S2-CRM-044】会员空间平台 · 互动纪要修改差异存储与互动历史查询

把互动对象接入通用变更历史：注册 9 个跟踪字段；纪要（`summary`）修改时**不存两份全文**，只在 `changes.summary` 里存 `{patch_to_old, old_len, new_len}` —— `patch_to_old` 是离线库 `diff-match-patch` 生成的、能把新正文还原为旧正文的补丁；`rebuild_summary(interaction_id, version)` 从当前正文与历次补丁反推任一历史版本；历史查询游标分页，每条带 `summary_version`。

- 技术栈：Python 3.11+ / FastAPI / SQLAlchemy 2 / Alembic / PostgreSQL 16 / `diff-match-patch`（纯 Python，离线）
- 交付：`app/`（字段注册、补丁存储、rebuild 工具与接口、历史查询、脱敏、IAM 桩）、`migrations/versions/`、`tests/`（39 个用例）、`.github/workflows/ci.yml`、`docs/test-results.txt`、README

## 1. 验收标准 1:1 对照

| 验收标准（原文） | 实现位置 | 断言测试 | 实测 |
| --- | --- | --- | --- |
| AC1 对同一纪要连续修改 5 次后，`rebuild_summary` 还原出的每个历史版本与当时正文完全一致 | `update_interaction` 每次纪要修改写一条补丁；`rebuild_summary` 逐条 `patch_apply` 回放；版本 1 = 创建时正文，编辑 5 次后共 6 个版本 | `test_five_edits_rebuild_every_historical_version`（HTTP，6 个版本逐个比对）<br>`test_the_rebuild_tool_reproduces_every_version_without_the_api`（工具函数 `rebuild_summary(id, version)`，同样 6 个版本） | 通过 |
| AC2 只改 `next_action` 时 `changes` 不含 `summary` 键 | `update_interaction` 按字段生成 entry，只有 `summary` 走补丁分支；`summary_version` 不变 | `test_a_next_action_edit_has_no_summary_key` | 通过 |
| AC3 5000 字纪要只改 1 个字时，该条历史 `changes` 的 JSON 长度小于 1000 字符 | `summary_patch`：`patch_make(new, old)` + `patch_toText`；`old_len/new_len` 只存整数，不存正文 | `test_a_one_character_change_in_a_5000_character_note_stays_small`（`ensure_ascii` 开/关都断言）<br>`test_a_single_character_edit_at_either_end_stays_small`（首字、末字位置同样 < 1000） | 通过 |

单字修改实测：5000 字正文只改中间 1 字时，该条 `changes` 的 JSON 为 **192 字符**（`patch_to_old` 为 `@@ -2497,9 +2497,9 @@` 一段，含前后各 4 字上下文；补丁文本是百分号编码的 ASCII，所以 `ensure_ascii` 开/关长度相同），远低于 1000 字上限。整条历史项（含 seq、actor、时间戳）为 368 字符。

其余交付项与测试：

| 交付项 | 位置 | 测试 |
| --- | --- | --- |
| 9 个跟踪字段注册（`type`、`occurred_at`、`contact_id`、`duration_minutes`、`summary`、`next_action`、`next_action_due`、`lead_id`、`opportunity_id`） | `app/models.py::TRACKED_FIELDS`；未注册字段 PATCH 返回 422（`extra="forbid"`） | `test_an_unregistered_field_is_refused` |
| 互动字段修改写入 `crm_change_log`（`record_change` 桩，签名与历史工单一致） | `app/changelog.py` | `test_record_change_accepts_the_published_signature`、`test_creation_writes_one_history_row` |
| 批量写入统一 `action=create`、`actor_type=service`，共用 `operation_id`，整批一个事务 | `app/services/interactions.py::batch_create` | `test_batch_write_logs_every_row_as_service_create`、`test_a_batch_with_one_bad_item_writes_nothing` |
| `GET /api/crm/interactions/{id}/history`，游标分页（limit 默认 20、最大 100），每条带 `summary_version` | `app/main.py`、`list_history` | `test_history_is_newest_first_with_versions`、`test_summary_version_does_not_drift_across_pages`、`test_limit_defaults_to_twenty_and_max_is_one_hundred`、`test_a_bad_cursor_is_refused` |
| 权限码 `crm.interaction.read` | `app/iam.py::require`，403 带 `details.required_permission` | `test_history_needs_the_read_permission` |
| 脱敏发生在补丁生成之前，历史回放同样是脱敏文本 | `app/privacy.py`、`_coerce` | `test_redaction_happens_before_the_patch_is_written`、`test_redacted_history_rebuilds_redacted_versions`、`test_a_free_text_next_action_is_redacted_in_the_history` |
| 并发修改不撕裂补丁链 | `SELECT … FOR UPDATE` 行锁，按 `seq` 回放 | `test_two_concurrent_summary_edits_keep_one_chain` |
| 迁移可在空库上升级、降级、再升级，`alembic check` 无差异 | `migrations/versions/b702e099ba55_…` | `test_migration_round_trip` |

## 2. 差异存储的语义

| 版本 | 存储 | 说明 |
| --- | --- | --- |
| v1（创建） | `crm_interaction.summary` 本身 | 创建行不写 `summary` 键，避免“创建”被当成一次正文版本 |
| v2…vN（每次改纪要） | `crm_change_log.changes.summary = {patch_to_old, old_len, new_len}` | `patch_make(new, old)` 的方向是 **新→旧**，所以 `patch_apply` 一次就退回上一版 |
| 其他字段修改 | `changes.<field> = {from, to}` | 不触碰 `summary` 键，`summary_version` 不变 |

- **版本号定义**：`version = 1 + 该行及之前发生的纪要修改条数`。历史接口按这个定义从表里数（而不是从当前版本沿当前页往下减），所以第二页、第三页的 `summary_version` 也不会漂移；最新一行的值等于互动对象的 `summary_version`。
- `rebuild_summary(id, version)`：取当前 `summary_version` 与目标版本之差 `needed`，按 `seq DESC` 取最近 `needed` 条含 `summary` 的历史，逐条 `patch_apply`；每步校验回放结果长度等于该条的 `old_len`，不匹配返回 `409 CRM_SUMMARY_LENGTH_MISMATCH`，而不是返回一段“看起来对”的文本。历史缺行返回 `409 CRM_SUMMARY_HISTORY_INCOMPLETE`，补丁失效返回 `409 CRM_SUMMARY_PATCH_CONFLICT`。
- **空正文约定**：`summary` 为 `null` 与空串是同一个文本版本，回放返回 `""`。因此把 `null` 写到空串上不产生新版本，把正文清空则产生一个正文为 `""` 的版本 —— “每个历史版本”因此总有确定文本，而不是可空值。
- `seq` 是 `BIGSERIAL` 列（identity）：同一毫秒内的连续修改也有唯一顺序，回放与游标分页都靠它，而不是依赖时间戳。游标只接受本接口真实返回过的正整数（`seq ≥ 1`），`0`、负数、非整数一律 `422 CRM_HISTORY_CURSOR_INVALID`。

## 3. 字段注册与脱敏

注册字段见上表（`app/models.py::TRACKED_FIELDS`）。未注册字段在 PATCH 时被拒绝（`extra="forbid"`，422），避免写入历史工单读不懂的键。

纪要写入前先脱敏（`app/privacy.py`）：手机号 → `[REDACTED_PHONE]`、邮箱 → `[REDACTED_EMAIL]`、18 位证件 → `[REDACTED_ID]`、16–19 位卡号 → `[REDACTED_CARD]`。脱敏发生在**补丁生成之前**，所以历史里回放出来的同样是脱敏后的文本；自由文本字段（`summary`、`next_action`）统一走同一规则，联系方式不会从 `next_action` 的历史里漏出去。测试断言原始号码/邮箱/证件在正文与全部 `changes` 中均不出现。

## 4. 接口与 rebuild 工具

```text
POST   /api/crm/interactions                201  创建（action=create, actor_type=user）
PATCH  /api/crm/interactions/{id}                 -> {"interaction","changes"}
POST   /api/crm/interactions/batch          201  批量写入（action=create, actor_type=service，共用 operation_id）
GET    /api/crm/interactions/{id}/history?limit=20&cursor=...   （limit 默认 20、最大 100）
GET    /api/crm/interactions/{id}/summary?version=N             rebuild_summary
```

`history` 每条：`{seq, action, actor_type, actor_id, reason, changes, summary_version, created_at}`；`summary_version` 是该行写入时生效的正文版本（最新一条等于当前版本，创建行是 1）。`next_cursor` 是本页最后一条的 `seq`，下一页取 `seq < cursor`。读接口需 `crm.interaction.read`，缺失返回 403 并给出 `details.required_permission`。

工单要求的核对工具函数可直接调用（不需要起 HTTP 服务）：

```python
from app.rebuild import rebuild_summary

assert rebuild_summary(interaction_id, 3) == "第二稿：……"     # 1 = 创建时正文
```

可选参数只有 `session=`（复用调用方的会话）和 `org_id=`（把查询钉在一个租户上）；两者都不给时按 `DATABASE_URL` 打开一个只读用途的会话。

## 5. 关键取舍

1. **补丁方向选“新→旧”**：本单要的是“从当前正文反推历史”，方向与用途一致，回放循环只做减法；若反向存储，回放要先重建整条链才能得到旧版。
2. **长度存整数而不是校验文本**：`old_len/new_len` 只用于回放后的一致性校验，不参与 diff，避免把正文再存一遍。
3. **`len()` 按码点计数**：与 PostgreSQL `char_length` 一致，emoji/中文不会因为 UTF-8 字节数产生偏差（`test_emoji_lengths_are_counted_in_code_points`）。
4. **创建行不含 `summary` 键**：否则“创建”会被当成一次正文版本，回放计数整体偏移一位。
5. **批量写入整批一个事务**：任一子项校验失败整批 422、零写入（`test_a_batch_with_one_bad_item_writes_nothing`），不会留下半批无历史的数据。
6. **版本号从表里数，不沿页递减**：游标分页的第二页若从“当前版本”重新起算，会把旧行标成最新版本（本单 QA 已复现并修正，见 `test_summary_version_does_not_drift_across_pages`）。
7. **一行锁串行化并发纪要修改**：`SELECT … FOR UPDATE` 让第二个写者在第一个提交后重新读取正文，补丁链不会分叉（`test_two_concurrent_summary_edits_keep_one_chain`）。

## 6. 运行与复现

```sh
python3 -m pip install -e '.[dev]'          # 含 diff-match-patch==20241021（纯 Python，无网络）
sh scripts/test.sh                          # 起本地 PG16（127.0.0.1:55432）→ 空库迁移 → ruff → mypy → pytest
```

`scripts/test.sh` 第一次会 `initdb` 到 `.pgdata/`，跑完自动 `pg_stop.sh`；要连已有服务器时：

```sh
export DATABASE_URL='postgresql+psycopg://user:pass@host:5432/db'
SKIP_PG=1 sh scripts/test.sh
```

手工逐步执行：

```sh
export DATABASE_URL='postgresql+psycopg://postgres:poc_local_pw@127.0.0.1:55432/qa_2887'
sh scripts/pg_start.sh
python3 -m alembic upgrade head       # 2 张表（crm_interaction / crm_change_log）
python3 -m alembic check              # No new upgrade operations detected.
python3 -m pytest -v                  # 39 passed
sh scripts/pg_stop.sh
```

本单实测环境（2026-12-13，独立 PostgreSQL 16.4 集群 + 全新 venv，从 PyPI 安装）：

```
postgres: PostgreSQL 16.4 on x86_64-pc-linux-gnu, compiled by gcc ... 64-bit
Running upgrade  -> b702e099ba55, interaction history schema
No new upgrade operations detected.              # alembic check
All checks passed!                               # ruff
Success: no issues found in 16 source files      # mypy
39 passed in 30.97s                            # pytest（含迁移 up/down 往返）
```

原始输出保存在 `docs/test-results.txt`。GitHub Actions 的 `.github/workflows/ci.yml` 用 `postgres:16` 服务跑同一组步骤（migrate → alembic check → ruff → mypy → pytest）。

规模验证（同一环境，探针脚本）：连续 120 次纪要修改后按 `limit=100` 游标翻两页，121 行 `summary_version` 严格递减且连续，`rebuild_summary` 逐个还原 1–121 版全部与当时正文一致。

## 7. 对接点

| 依赖工单 | 桩位置 | 替换方式 |
| --- | --- | --- |
| S2-IAM | `app/iam.py::principal_from_headers` | 换 IAM 客户端，返回同一 `Principal`（`user_id`、`org_id`、`permissions`） |
| 企业变更历史 `record_change` | `app/changelog.py::record_change` | 签名保持 `record_change(session, object_type, object_id, action, before, after, actor, reason=None, operation_id=None)`；本单额外用两个仅关键字参数（`changes`、`actor_type`），已有调用方不受影响。函数体换成写真实 `crm_change_log`，本单其余代码不变 |

## 8. 数据与安全

- 测试只用虚构纪要、虚构手机号 `13800138000`、虚构邮箱 `buyer@example.com`、虚构证件号，并断言这些值不落库。
- 所有读写按 `X-Org-Id` 收口，跨租户 404；`crm_change_log` 的租户由 `session.info["org_id"]` 在请求入口绑定，无法写出无租户的日志行。
- `diff-match-patch` 为本地库，不发起任何网络请求；依赖仅 FastAPI / SQLAlchemy / psycopg / Alembic。
- 数据库连接串、端口、密码只从环境变量读取；仓库不含任何凭据。
