# 可追溯性 / Provenance · #17145

| 项 | 内容 |
|---|---|
| 任务 ID | 17145 |
| 标题 | 网约车计价多轮需求演进：里程计费→时长与夜间附加→高峰溢价与优惠券最低价→预约取消费与司机分成 |
| 类型 / 领域 | 多轮需求演进的持续维护 · 地图与出行 · expert · Ultra Long Horizon（估算 18h / 72h 窗口） |
| 作者 | maple-api（原创，2026-12-26 初版；2026-12-28 第三方对抗性 QA 加固） |
| 初版位置 | 本地 PoC `bids-20261226/17145`（归档，不改动） |
| 加固版本 | `poc-17145`（本仓库，公开 GitHub 仓库交付） |
| 构造方式 | 依据题面规格从零编写参考解、判分测试、变异体、遥测回放与审计记录；未使用任何第三方代码、题面或数据集 |
| 外部素材 | 无。所有行程、乘客、司机、区域、优惠券代码、时间戳与金额均为测试内联生成的虚构夹具（`fx_` 前缀，94 个字面量） |
| 真实数据 / 凭证 / 隐私 | 无（审计脚本对夹具字面量与凭证形态做静态扫描，0 命中） |
| 运行期依赖 | Python 3.12 标准库 + sqlite3（PSF License / Public Domain） |
| 判分工具依赖 | pytest、ruff、mypy、PyYAML（MIT 系许可，仅开发/判分） |
| 授权 | 见根目录 `LICENSE` 与 `docs/SOURCES.md`：允许买方用于 AI 模型训练与评测、改写加工与再分发 |
| 复现产物 | `docs/test-results.txt`（`sh scripts/run.sh` 原样输出，绝对路径已脱敏）、`docs/mutation_report.json`（86 个变异体）、`docs/run-telemetry.jsonl`、`docs/audit_record.json` |
| 提交历史 | 公开仓库 `clawhunt-17145-maps-evolving-maintenance` 的 Git 提交保留每一步构造记录 |

## 对抗性 QA 加固记录（2026-12-28）

对初版 PoC（`bids-20261226/17145`：instruction 4,810 字节 / 31 行；15 条测试；3 个变异体；`audit_record.json` 为 pending；无 `environment/`、`LICENSE`、`docs/PROVENANCE.md`、`docs/dag.md`、遥测、CI）逐函数做输入矩阵、异常优先级、布尔/浮点边界、SQL 触发器故障注入与静态检查，实际探针（Python 3.12.16 / SQLite 3.46.1）共发现并修复以下真实缺陷：

| # | 发现（初版实测） | 处置 |
|---|---|---|
| 1 | 初版 `instruction.md`（4,810 字节）只有 7 条目标概述：未列 17 常量取值与类型、17 异常触发条件、11 个函数签名与返回 dict 键序（仅写 8 个键名）、5 表 DDL 列序/主键/`CHECK`/`UNIQUE`/索引、各接口判定顺序与异常优先级、里程/时长/夜间/溢价/优惠券/最低价/分成公式与舍入、边界与数值示例 → 仅依据题面的模型必然漏实现或口径不一致 | 重写 `instruction.md`（28,583 字符 / 429 行）：逐字列全上述规格、边界速查表与 10 个数值示例；`test_instruction_documents_public_api` 校验 130+ 符号与 50+ 短语，`validate_structure.py` 每次 gate 复核 |
| 2 | **`bool` 冒充 `int`/`float` 全面通过（实测）**：`quote(conn, True, 0, …)` 返回 `distance_cents=1, final=801`；`quote(conn, 1000, True, …)` 返回 `time_cents=30`；`quote(…, version=True)` 返回 `version=1`；`create_coupon(…, value=True)` 成功写入 `value=1`；`create_coupon(…, min_fare_cents=True)` 成功 | 新增 `_is_int`（`isinstance(value, bool)` 排除）与 `_is_number`（排除 `bool` 且 `math.isfinite`）；`distance_m`/`duration_sec` 非 int（含 `bool`、`1.5`、`"100"`）→ `InvalidDistance`/`InvalidDuration`；`version`/`target` → `UnknownVersion`；`bp` → `InvalidSurge`；券字段 → `InvalidCoupon`；`now`/`at`/`scheduled_at`/`expires_at` → `ValueError` |
| 3 | **`NaN`/`Inf` 绕过比较并污染结果（实测）**：`quote(conn, NaN, 0, …)` 返回含 `distance_cents=nan, surge_cents=nan, final_cents=nan` 的 dict；`quote(conn, 1000, NaN, …)` 泄漏 `ValueError: cannot convert float NaN to integer`（不是 `InvalidDuration`）；`quote(…, NaN)` 同样泄漏；`set_surge(conn, "A", NaN, 1.0)` 越过范围检查后撞 `NOT NULL constraint failed: zones.surge_bp`（SQLite 把 NaN 存成 NULL）；`create_coupon(…, expires_at=NaN)` 成功写入且 `expires_at` 变 `NULL` → 永不过期 | 全局 `math.isfinite` 守卫：`at`/`now`/`scheduled_at`/`expires_at` 非有限数 → `ValueError`；数值型业务参数（distance/duration/bp/券字段/version）按各自业务异常拒绝；零写入 |
| 4 | **浮点版本号被接受（实测）**：`quote(…, version=4.0)` 返回 `version=4.0`（`4.0 == 4` 为真）并写入 `pricing_version` REAL | 版本必须 `_is_int` 且 `in (1,2,3,4)`，否则 `UnknownVersion` |
| 5 | **空白/非 `str` 文本未校验（实测）**：`quote(conn, 1000, 0, "  ", NOON)` 与 `zone=None` 照常计价返回 1500；`set_surge(conn, None, …)` 泄漏 `AttributeError: 'NoneType' object has no attribute 'strip'`；`create_coupon(conn, "  ", …)` 成功写入空白 code；`create_ride(conn, "   ", …)` 成功写入空白 `ride_id`，rider/driver/zone 完全未校验 | 统一 `_require_text`：必须 `isinstance(str)` 且 `strip() != ""`（否则 `ValueError`），原样存储不裁剪（`" fx_t_r3 "` ≠ `"fx_t_r3"` 测试锁定） |
| 6 | **多步写入无原子性（实测）**：`complete_ride` 在 `driver_payouts` 触发器 `RAISE(ABORT)` 后同一连接看到 `rides.status='COMPLETED'`、`completed_at` 已写、`coupons.used=1` 而 `driver_payouts` 0 行且 `in_transaction=True`；`migrate` 在 `schema_migrations` 触发器中止后 `rides` 表已建却被提交（`executescript` 隐式提交），留下半套 schema | 6 个写接口（`migrate`、`set_surge`、`create_coupon`、`create_ride`、`complete_ride`、`cancel_ride`）全部包进 `SAVEPOINT sp_... / ROLLBACK TO SAVEPOINT / RELEASE`，迁移改用逐条 `execute()`（不用 `executescript`）；新增 4 条触发器故障注入测试 + 14 条失败调用全表快照逐行相等测试 + 调用方事务保留测试 |
| 7 | **表结构无 `CHECK`/`UNIQUE`/索引（实测）**：裸 INSERT 可写入 `distance_m=0, duration_sec=-5, status='BUSY', pricing_version=9, base_cents=-1, final_cents=-9` 的行；除 `idx_rides_rider` 与主键/`driver_payouts.ride_id UNIQUE` 外无任何约束或索引 | 5 表补齐 `CHECK`（`length(trim(...))>0`、枚举、`>= 0`、`distance_m` 上限 2000000、`surge_bp` 10000..20000、`PCT` 1..100、`used IN (0,1)`）与 `UNIQUE`；4 个索引 `idx_rides_rider` / `idx_rides_driver` / `idx_coupons_used` / `idx_payouts_driver`；测试用 `PRAGMA table_info`、`sqlite_master`、28 条裸写违约束与 2 条唯一约束复核逐项锁定 |
| 8 | **`set_surge` 的 `now` 参数被忽略**：`zones` 表无 `updated_at` 列，`now` 只是占位参数 | `zones(zone, surge_bp, updated_at)`；`set_surge` 校验 `now` 有限并写入/刷新 `updated_at`（upsert `ON CONFLICT(zone) DO UPDATE`） |
| 9 | **未迁移/低版本 schema 泄漏 `sqlite3.OperationalError`（实测）**：schema 2 上 `quote(…, version=3)` → `no such table: zones`；空库上 `create_ride(…, version=4)` → `no such table: rides`；`driver_earnings`/`compat_report` 在空库 → `no such table: rides`（不是文档化行为） | `quote` 在 `ver >= 3` 且 schema < 3 → `FeatureUnavailable`（v1/v2 为纯公式可在空库显式调用）；`create_ride` 在 `schema_version is None` → `UnknownVersion`；`driver_earnings`/`compat_report` 在空库返回全 0 / 空字典（`schema_version: None`） |
| 10 | **优惠券判定顺序与题面列举不一致**：初版实现先 `used` 后 `min_spend`，而客户需求原文列举为「过期 → 未达门槛 → 已核销」 | 统一为 `UnknownCoupon → CouponExpired → CouponMinSpend → CouponUsed`，§5.6 写明优先级，`test_quote_coupon_priority_order` 用组合券（过期+已用+未达门槛等）锁定 |
| 11 | **`SCHEDULED` 行 `scheduled_at` 为 `NULL` 时 `complete_ride` 泄漏 `TypeError`**（`float(None)`） | 加 `scheduled_at is not None` 守卫；`cancel_ride` 对 `scheduled_at IS NULL` 的 `SCHEDULED` 行按需罚（500）处理并写进 §5.9 |
| 12 | **边界与语义未锁定**：`duration_sec=0/59/60/61/120/121`、22:59:59/23:00:00/04:59:59/05:00:00 与负时间戳、夜间四舍五入进位（1204→241）与舍去（1201→240）、`bp=10001` 溢价舍入到 0、`PCT` 四舍五入（2105→211 / 2095→210）、`expires_at == at` 允许、`pre == min_fare` 允许、`max_discount=0` 不封顶、最低价把 `final` 抬到 `pre` 之上时 `discount_cents=0`（不是负数）、`scheduled_at == now` 非法、`complete` 在 `scheduled_at` 等号允许、取消 300 秒等号、DRIVER/v3 免罚、取消不核销券不写分成、v3 完成 share=0、`compat_report` 含全部状态且键为字符串、返回 dict 键序 | 全部写入 `instruction.md` §5/§7/§8 并新增对应测试 |
| 13 | **只读/连接语义未测试**：无 `total_changes`/`in_transaction` 只读断言、无 `sqlite3.Row`、无同文件双连接可见性、无调用方事务保留测试 | 新增 `test_quote_is_read_only`、`test_driver_earnings_breakdown_and_readonly`、`test_compat_report_states_and_readonly`、`test_row_factory_connection_full_lifecycle`、`test_multi_connection_file_db_visibility`、`test_caller_transaction_preserved_on_failure_and_committed_on_success` |
| 14 | **初版交付证据不足**：15 条测试、3 个变异体、`audit_record.json` 为 `pending`、`mutation_report.json` 无 `task_id`/`description`/`failed_tests`/`python`；无 `environment/`、`LICENSE`、`docs/{PROVENANCE,model-trial,anti-cheat-audit,dag}.md`、`docs/run-telemetry.jsonl`、`.github/workflows/ci.yml`；`run.sh` 不写 `docs/test-results.txt`；`validate_structure.py` 只查 6 个键 | 扩充为 **62 条测试**（14 包级 + 48 行为/边界/对抗，autouse 禁网夹具）、**86 个语义变异体 100% 被杀**（逐条记录 `description`/`failed_tests`/`python`/`task_id`）、**7 项反作弊审计**（`docs/anti-cheat-audit.md`）、洁净室模型试做（555 行 / 62 passed，`docs/model-trial.md`）、`environment/`、`LICENSE`、完整 `docs/`、`.github/workflows/ci.yml`、README AC 1:1 对照；`run.sh` 脱敏写 `docs/test-results.txt`；`validate_structure.py` 每次 gate 复核全部静态不变量 |
| 15 | **异常优先级未定义**：`create_ride`（`ValueError` 文本 → `now` → 未迁移 → 版本 → `ver > current` → `DuplicateRide` → 预约规则 → `quote` 异常）、`quote`（distance → duration → zone → at → version → schema 门槛 → coupon）、`complete_ride`（`now` 先校验 → `UnknownRide` → `RideStateError` → `TooEarly`）、`cancel_ride`（`by` → 文本 → `now` → `UnknownRide` → `RideStateError`） | §5 每个接口写出 1→n 判定顺序，`test_exception_priority_matrix` 与 `test_create_ride_duplicate_and_version_errors`、`test_failed_calls_leave_tables_byte_identical` 逐项断言 |

## 评测维度加固（新增覆盖）

- **边界值**：`distance_m` `1`（里程费 1）/ `1500`（300）/ `1501`（301）/ `2000000`（final 400800）；`duration_sec` `0/59/60/61/120/121`；夜间 `22:59:59` 白天 / `23:00:00` 夜间 / `04:59:59` 夜间 / `05:00:00` 白天 / `-1.0` 夜间 / `+86400` 同日同时段；夜间四舍五入 `1204→241`（进位）与 `1201→240`（舍去）；溢价 `bp=10000` 合法 0、`10001`→0、`10500` 且 subtotal 1010 → 51（50.5 进位）、subtotal 1001 → 50；`bp=20000` 2 倍；券 `PCT=100` 合法、`101` 非法、`FIXED=100000` 合法；`expires_at == at` 允许、`+0.01` 过期；`pre == min_fare` 允许、`+1` 拒绝；`max_discount=0` 不封顶；最低价 `1300→1500 discount 0`、`1600-300→1500 discount 100`、`2100-2000→1500 discount 600`；预约 `scheduled_at == now` 非法、`now+0.01` 合法；完成 `scheduled_at - 0.01 → TooEarly`、等号允许；取消 `scheduled - now == 300` 免费 / `299.99` 收费、`now - created == 300` 免费 / `300.01` 收费、`now > scheduled` 的 SCHEDULED 收费；分成 `1599→1279`（向下）、`1900→1520`、`2520→2016`。
- **类型 / 浮点矩阵**：`bool`（`True`/`False`）对 `distance_m`/`duration_sec`/`version`/`target`/`bp`/券字段/`now`/`at`/`scheduled_at`/`expires_at` 全部拒绝；`NaN`/`Inf`/`-Inf` 对数值位全部拒绝且零写入；空白串（`""`、`"   "`、`"\t\n"`、`"\u3000"`）与非 `str`（`None`、`int`、`bytes`）对全部文本位 → `ValueError`；`" fx_t_r3 "` 与 `"fx_t_r3"` 原样存储互不相等。
- **异常优先级**：见加固记录 #15；`UnknownCoupon` 优先于过期/门槛/已用（券不存在时），`CouponExpired` 优先于 `CouponMinSpend` 优先于 `CouponUsed`。
- **事务 / 幂等**：`init_db` 重复调用保留数据；`migrate` 幂等（`applied_at` 不被改写）且缺口补齐不丢数据；`set_surge` upsert 覆盖；`complete_ride` 不重复写 `driver_payouts`（预置行被保留）；4 条触发器 `RAISE(ABORT)` 回滚测试（`migrate`、`create_ride`、`complete_ride`、`cancel_ride`）验证零残留与重试成功；14 条失败调用后全表快照逐行相等；调用方未提交事务在失败后保留（`in_transaction=True`），成功路径被一并 `commit()`。
- **确定性**：参考解仅导入 `math, sqlite3, typing`；无时钟/随机/网络；无 f-string SQL；全部计算为整数运算（`//`、`ceil` 用整数公式），返回 dict 键序由 `list(out.keys())` 锁定。
- **连接形态 / 只读**：`sqlite3.Row` 连接全流程可用；同文件双连接在 `commit()` 后互相可见；只读函数调用前后 `conn.total_changes` 不变且 `in_transaction=False`。
- **端到端演进**：单连接从 v1 逐级迁移到 v4，每级下单并完成，验证旧单价格不被重算、券只在完成时核销、v3 完成无分成而 v4 有、`compat_report` 聚合全状态。
- **反作弊 / 静态**：94 个 `fx_` 夹具字面量在参考解中 0 命中；凭证形态 0 命中；starter 为 192 字节 `NotImplementedError` 桩；空提交必失败（`run.sh` 第 2/7 步）。
