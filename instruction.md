# 任务：网约车计价多轮需求演进：里程计费→时长与夜间附加→高峰溢价与优惠券最低价→预约取消费与司机分成

## 0. 背景

一家网约车平台的计价规则四轮连改：最早只有起步价加里程；后来加了按分钟时长费和夜间附加；再后来高峰要动态溢价（最高 2 倍）、平台发固定和百分比优惠券、还要保底最低价；最后要做预约单（按预约时刻锁价）、5 分钟外免费取消与 5 分钟内扣 500 取消费、司机 80% 分成。每次改规则都不能重算旧单，迁移脚本还要能重复执行。团队需要把这套演进做成一个可复现、可判分的工程环境。

本任务要求你在这个仓库里交付一个**可复现、可判分的 Harbor 任务环境**：完整的任务说明（本文件）、可稳定复现的环境骨架（`environment/`）、空提交骨架（`starter/`）、参考解（`solution/`）、判分测试（`tests/test_outputs.py`）、一键门禁（`scripts/run.sh`）、变异测试（`scripts/mutation_check.py`）、里程碑拆解与依赖图（`milestones.json` + `docs/dag.md`）、里程碑遥测回放（`scripts/run_milestones.py` → `docs/run-telemetry.jsonl`）、模型试做与反作弊审计记录（`docs/audit_record.json`、`docs/model-trial.md`、`docs/anti-cheat-audit.md`）、来源与授权说明（`docs/SOURCES.md`、`docs/PROVENANCE.md`、`LICENSE`）、以及 GitHub Actions CI（`.github/workflows/ci.yml`）。

**被评测对象是 `app/ride_fare_evolution.py` 这一个模块。** 参考解与判分测试都必须严格实现并锁定下面第 2–8 节的全部契约；`instruction.md` 本身必须逐字写明这些契约（常量、异常、函数签名、表结构 DDL、判定顺序、边界、舍入公式与返回形态），使只读本文件与 `starter/` 桩的模型也能从零写出通过判分的实现。

## 1. 运行环境与交付约定

- **Python 3.12**（开发与判分实测 3.12.16），仅标准库 + `sqlite3`（SQLite 3.46.1）；**无网络访问**（判分测试用 autouse 夹具把 `socket.socket` / `socket.create_connection` 置为抛错），无第三方 SDK、无 GPU、无外部服务。
- 交付目录：`app/`（包内模块 `ride_fare_evolution.py`），`HARBOR_WORKDIR` 指向提交根目录（判分测试把 `HARBOR_WORKDIR` 放进 `sys.path` 后 `import app.ride_fare_evolution`；未设置时默认为仓库的 `solution/` 目录）。`starter/` 是空提交骨架（未实现桩），`solution/solve.sh <workdir>` 把参考解注入提交目录。
- 金额统一用**整数分（cents）**；时间戳统一用 **Unix 秒（float）**，时区无关；所有时间由调用方以 `now` / `at` 实参传入，**实现不得读取系统时钟、随机源或环境变量**。
- 运行期配置只读环境变量，代码内不得出现任何真实凭证、真实个人数据或生产数据；测试夹具全部为虚构内联字面量。
- 数据库连接 `conn` 为调用方可控的 `sqlite3.Connection`（`:memory:` 或单文件均可，允许 `row_factory = sqlite3.Row`）。每个写接口在成功结束时 `commit()`；失败时只回滚本函数自己的写入（见第 6 节）。
- 所有 SQL 必须参数化（运行期值以 `?` 绑定）；不得把 f-string 插值进 `execute()` 的 SQL 文本。DDL、`ORDER BY`（如有）与 `SAVEPOINT` 名使用固定字面量。
- 时区无关的「小时」一律按时间戳的 UTC 秒值计算：`hour = int((ts % 86400) // 3600)`（`ts % 86400` 先取当天秒数 0..86399，`// 3600` 得 0..23）。
- 单文件数据库为**唯一存储**；不得读写文件系统、网络或环境变量。

## 2. 公共接口总表

### 2.1 模块常量（必须逐字存在且取值/类型一致）

| 常量 | 取值 | 类型 | 含义 |
|---|---|---|---|
| `BASE_FARE_CENTS` | `800` | `int` | 起步价（分），v1 起所有版本固定 |
| `PER_KM_CENTS` | `200` | `int` | 每公里里程费（分），按米向上取整 |
| `PER_MIN_CENTS` | `30` | `int` | 每分钟时长费（分），按分钟向上取整（v2+） |
| `NIGHT_SURCHARGE_BP` | `2000` | `int` | 夜间附加万分比（20%，v2+） |
| `NIGHT_START_HOUR` | `23` | `int` | 夜间起始 UTC 小时（含 23 点） |
| `NIGHT_END_HOUR` | `5` | `int` | 夜间结束 UTC 小时（不含 5 点） |
| `MIN_FARE_CENTS` | `1500` | `int` | 行程最低价（分），仅 v3/v4 生效 |
| `SURGE_BASE_BP` | `10000` | `int` | 溢价基准万分比（100% = 不溢价，v3+） |
| `SURGE_CAP_BP` | `20000` | `int` | 溢价上限万分比（最高 2 倍，v3+） |
| `CANCEL_FREE_WINDOW_SEC` | `300.0` | `float` | 免费取消窗（秒，5 分钟，v4） |
| `CANCEL_FEE_CENTS` | `500` | `int` | 超过免罚窗的取消费（分，v4） |
| `DRIVER_SHARE_PCT` | `80` | `int` | 司机分成百分比（v4，向下取整） |
| `MAX_DISTANCE_M` | `2000000` | `int` | `distance_m` 合法上限（米） |
| `VALID_VERSIONS` | `(1, 2, 3, 4)` | `tuple[int, ...]` | 合法计价版本集合 |
| `VALID_STATUSES` | `("ONGOING", "SCHEDULED", "COMPLETED", "CANCELLED")` | `tuple[str, ...]` | `rides.status` 合法取值 |
| `VALID_CANCELLERS` | `("RIDER", "DRIVER")` | `tuple[str, ...]` | `cancel_ride` 的 `by` 合法取值 |
| `VALID_COUPON_KINDS` | `("FIXED", "PCT")` | `tuple[str, ...]` | 优惠券类型 |

另需导出以下状态字面量（`str`，供实现引用，判分测试不强制其变量名，但字面量必须一致）：行程状态 `ONGOING` / `SCHEDULED` / `COMPLETED` / `CANCELLED`；取消方 `RIDER` / `DRIVER`；优惠券类型 `FIXED` / `PCT`。

### 2.2 异常类（共 17 个，全部直接继承 `Exception`，不得互相继承，也不得继承 `ValueError`）

| 异常 | 触发条件 |
|---|---|
| `UnknownVersion` | `target`/`version` 不是 1..4 的 `int`（`bool` 不算 `int`）；`quote`/`create_ride` 在未迁移（`schema_version` 为 `None`）时没有可用版本 |
| `MigrationRegression` | `migrate` 的 `target < 当前 schema_version` |
| `FeatureUnavailable` | schema 或 pricing version 尚未提供该功能：`set_surge`/`create_coupon` 需要 schema ≥ 3；`quote` 在 `version >= 3` 时需要 schema ≥ 3；`quote` 带 `coupon_code` 需要 `version >= 3`；`create_ride` 指定 `version > schema` 或 `scheduled_at` 且 `version < 4` |
| `InvalidDistance` | `distance_m` 不是 `int`（`bool` 不算 `int`）或 `<= 0` 或 `> MAX_DISTANCE_M`（2000000） |
| `InvalidDuration` | `duration_sec` 不是 `int`（`bool` 不算 `int`）或 `< 0` |
| `InvalidSurge` | `bp` 不是 `int`（`bool` 不算 `int`）或 `< 10000` 或 `> 20000` |
| `InvalidCoupon` | `kind` 不在 `FIXED`/`PCT`；`value` 不是 `int` 或 `<= 0`；`PCT` 的 `value > 100`；`min_fare_cents` 或 `max_discount_cents` 不是 `>= 0` 的 `int` |
| `DuplicateCoupon` | `coupons.code` 已存在 |
| `UnknownCoupon` | `quote` 的 `coupon_code` 不在 `coupons` 表 |
| `CouponExpired` | 券的 `expires_at` 非空且 `expires_at < at`（等于允许） |
| `CouponMinSpend` | 券的 `pre < min_fare_cents`（等于允许） |
| `CouponUsed` | 券的 `used == 1`（已核销） |
| `DuplicateRide` | `rides.ride_id` 已存在 |
| `UnknownRide` | `ride_id` 不在 `rides` 表 |
| `InvalidSchedule` | `create_ride` 的 `scheduled_at <= now`（等于也非法） |
| `RideStateError` | 行程存在但当前状态不是 `ONGOING`/`SCHEDULED`（`complete_ride`/`cancel_ride`） |
| `TooEarly` | `complete_ride` 时行程为 `SCHEDULED` 且 `now < scheduled_at`（等于允许） |

参数**类型/空白违例**（空白或非 `str` 的 ID/zone/code、非有限数的 `now`/`at`/`scheduled_at`/`expires_at`、非法 `by`）一律抛内建 `ValueError`（不是上表业务异常）。

上表异常与 `ValueError` 的**消息文本不计分**：判分只检查异常类型（`type`/`isinstance`）与调用后的数据库状态；异常实参（如 `DuplicateRide(ride_id)`）可自选，但建议带上相关 ID 便于排障。

### 2.3 函数签名与返回形态（11 个公开函数）

| 函数 | 签名 | 返回 |
|---|---|---|
| `init_db` | `(conn)` | `None` |
| `schema_version` | `(conn)` | `int \| None`（无表或无行时 `None`） |
| `migrate` | `(conn, target, now)` | `int`（迁移后目标版本，即 `target`） |
| `set_surge` | `(conn, zone, bp, now)` | `None` |
| `create_coupon` | `(conn, code, kind, value, min_fare_cents, max_discount_cents, expires_at=None)` | `None` |
| `quote` | `(conn, distance_m, duration_sec, zone, at, version=None, coupon_code=None)` | `dict[str, int]`（8 个键，键序见 §5.6） |
| `create_ride` | `(conn, ride_id, rider_id, driver_id, distance_m, duration_sec, zone, now, version=None, coupon_code=None, scheduled_at=None)` | `int`（`final_cents`） |
| `complete_ride` | `(conn, ride_id, now)` | `int`（该行程 `final_cents`） |
| `cancel_ride` | `(conn, ride_id, by, now)` | `int`（本次取消费，分） |
| `driver_earnings` | `(conn, driver_id)` | `dict[str, int]`（键序 `trips`, `gross_cents`, `share_cents`） |
| `compat_report` | `(conn)` | `dict`（键序 `schema_version`, `rides_by_version`, `rides_by_status`, `total_final_cents`） |

`inspect.signature` 参数名、顺序与默认值必须与上表逐字一致（`expires_at=None`、`version=None`、`coupon_code=None`、`scheduled_at=None`）。

## 3. 输入校验总则

- **整数判定**：`_is_int(v)` 即 `isinstance(value, int) and not isinstance(value, bool)`（形参记作 v）。`True`/`False` 永远不算 `int`，`1.0` 也不是 `int`。
- **数值/时间戳判定**：`now`、`at`、`scheduled_at`、`expires_at` 必须是 `int` 或 `float`、不是 `bool`、且 `math.isfinite(float(v))` 为真；`NaN`、`Inf`、`-Inf`、字符串、`None` 一律 `ValueError`。
- **文本判定**：`ride_id`、`rider_id`、`driver_id`、`zone`、`code`、`coupon_code` 必须是 `str` 且 `strip()` 非空（`""`、`"   "`、`"\t\n"`、全角空格都非法）；**原样存储，不裁剪**（`" Z "` 与 `"Z"` 是两个不同值）。非 `str`（`None`、`int`、`bytes`）同样 `ValueError`。
- **版本判定**：`version`/`target` 必须是 `_is_int` 且 `in (1, 2, 3, 4)`，否则 `UnknownVersion`。
- 校验顺序按 §5 各接口写明的 1→n 顺序执行；先触发的异常生效，违反顺序的调用不得有任何数据库副作用。
- 写接口失败时不得留下部分写入（见第 6 节）。

## 4. 数据库模式（DDL）

迁移 `1 → 2 → 3 → 4` 顺序执行，全部语句带 `IF NOT EXISTS`。`migrate(conn, target, now)` 依次执行每个尚未应用的版本，并在 `schema_migrations` 写入 `(version, applied_at=now)`（同一批迁移的多个版本共用同一个 `now`）。

### v1（`migrate(conn, 1, now)`）

```sql
CREATE TABLE IF NOT EXISTS schema_migrations (
    version INTEGER PRIMARY KEY CHECK(version BETWEEN 1 AND 4),
    applied_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS rides (
    ride_id TEXT PRIMARY KEY CHECK(length(trim(ride_id)) > 0),
    rider_id TEXT NOT NULL CHECK(length(trim(rider_id)) > 0),
    driver_id TEXT NOT NULL CHECK(length(trim(driver_id)) > 0),
    zone TEXT NOT NULL CHECK(length(trim(zone)) > 0),
    distance_m INTEGER NOT NULL CHECK(distance_m > 0 AND distance_m <= 2000000),
    duration_sec INTEGER NOT NULL CHECK(duration_sec >= 0),
    scheduled_at REAL,
    created_at REAL NOT NULL,
    completed_at REAL,
    cancelled_at REAL,
    status TEXT NOT NULL CHECK(status IN ('ONGOING', 'SCHEDULED', 'COMPLETED', 'CANCELLED')),
    pricing_version INTEGER NOT NULL CHECK(pricing_version BETWEEN 1 AND 4),
    base_cents INTEGER NOT NULL CHECK(base_cents >= 0),
    distance_cents INTEGER NOT NULL CHECK(distance_cents >= 0),
    time_cents INTEGER NOT NULL CHECK(time_cents >= 0),
    night_cents INTEGER NOT NULL CHECK(night_cents >= 0),
    surge_cents INTEGER NOT NULL CHECK(surge_cents >= 0),
    discount_cents INTEGER NOT NULL CHECK(discount_cents >= 0),
    final_cents INTEGER NOT NULL CHECK(final_cents >= 0),
    coupon_code TEXT,
    cancel_fee_cents INTEGER NOT NULL DEFAULT 0 CHECK(cancel_fee_cents >= 0),
    cancelled_by TEXT CHECK(cancelled_by IS NULL OR cancelled_by IN ('RIDER', 'DRIVER'))
);
```

### v2（`migrate(conn, 2, now)`）—— 仅索引

```sql
CREATE INDEX IF NOT EXISTS idx_rides_rider ON rides (rider_id);
CREATE INDEX IF NOT EXISTS idx_rides_driver ON rides (driver_id, status);
```

### v3（`migrate(conn, 3, now)`）—— 区域溢价表与优惠券表

```sql
CREATE TABLE IF NOT EXISTS zones (
    zone TEXT PRIMARY KEY CHECK(length(trim(zone)) > 0),
    surge_bp INTEGER NOT NULL DEFAULT 10000 CHECK(surge_bp >= 10000 AND surge_bp <= 20000),
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS coupons (
    code TEXT PRIMARY KEY CHECK(length(trim(code)) > 0),
    kind TEXT NOT NULL CHECK(kind IN ('FIXED', 'PCT')),
    value INTEGER NOT NULL CHECK(value > 0),
    min_fare_cents INTEGER NOT NULL CHECK(min_fare_cents >= 0),
    max_discount_cents INTEGER NOT NULL CHECK(max_discount_cents >= 0),
    expires_at REAL,
    used INTEGER NOT NULL DEFAULT 0 CHECK(used IN (0, 1)),
    CHECK(kind <> 'PCT' OR (value >= 1 AND value <= 100))
);
CREATE INDEX IF NOT EXISTS idx_coupons_used ON coupons (used);
```

### v4（`migrate(conn, 4, now)`）—— 司机分成表

```sql
CREATE TABLE IF NOT EXISTS driver_payouts (
    payout_id INTEGER PRIMARY KEY AUTOINCREMENT,
    driver_id TEXT NOT NULL CHECK(length(trim(driver_id)) > 0),
    ride_id TEXT NOT NULL UNIQUE CHECK(length(trim(ride_id)) > 0),
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payouts_driver ON driver_payouts (driver_id);
```

### 列序与表约束（判分用 `PRAGMA table_info` 与 `sqlite_master` 锁定）

- `schema_migrations(version, applied_at)`、`zones(zone, surge_bp, updated_at)`、`coupons(code, kind, value, min_fare_cents, max_discount_cents, expires_at, used)`、`driver_payouts(payout_id, driver_id, ride_id, amount_cents, at)`。
- `rides` 列序见上：`ride_id, rider_id, driver_id, zone, distance_m, duration_sec, scheduled_at, created_at, completed_at, cancelled_at, status, pricing_version, base_cents, distance_cents, time_cents, night_cents, surge_cents, discount_cents, final_cents, coupon_code, cancel_fee_cents, cancelled_by`。
- 合法索引名：`idx_rides_rider`、`idx_rides_driver`、`idx_coupons_used`、`idx_payouts_driver`。

## 5. 各接口契约

### 5.1 `init_db(conn) -> None`

- 仅确保控制表存在（`CREATE TABLE IF NOT EXISTS schema_migrations ...`，与 v1 中定义一致），**不插入任何版本行**，随后 `commit()`。
- 幂等：重复调用保留已有表与数据；空库 `schema_version(conn)` 仍返回 `None`。
- 允许在不调用 `init_db` 的连接上直接 `migrate`（v1 会自行建表）。

### 5.2 `schema_version(conn) -> int | None`

- `schema_migrations` 表不存在 → `None`；表存在但 0 行 → `None`；否则返回 `MAX(version)`（`int`）。
- 只读、无副作用。

### 5.3 `migrate(conn, target, now) -> int`

判定顺序：
1. `target` 不是 `_is_int` 或不在 `(1, 2, 3, 4)` → `UnknownVersion`。
2. `now` 非有限数 / 非数值 → `ValueError`。
3. `current = schema_version(conn)`；`current is not None and target < current` → `MigrationRegression`。
4. 收集已应用的版本集合 `applied`（`current is None` 时为空集）；对 `version in range(1, target + 1)`：若 `version not in applied`，依次执行该版本的全部 DDL 语句，并 `INSERT INTO schema_migrations (version, applied_at) VALUES (version, now)`。
5. `commit()`，返回 `target`。

要点：
- 幂等：对已迁移到 `target` 的库再次 `migrate(conn, target, now2)` 不执行任何 DDL、不新增行、不改写既有 `applied_at`，仍返回 `target`。
- `migrate(conn, 3, now)` 在空库上一次应用 1、2、3，三行 `applied_at` 都等于 `now`。
- 若 `schema_migrations` 存在缺口（例如已有 1、3 行而缺 2 行），`migrate(conn, 4, now)` 只补 2、4 两行并保持既有行不变。
- 整批迁移在一个 `SAVEPOINT sp_migrate` 内完成：任何一步失败 `ROLLBACK TO SAVEPOINT` 后原样抛出，不留下半套表或半套版本行。

### 5.4 `set_surge(conn, zone, bp, now) -> None`

判定顺序：
1. `(schema_version(conn) or 0) < 3` → `FeatureUnavailable`。
2. `zone` 空白/非 `str` → `ValueError`。
3. `bp` 不是 `_is_int` 或 `< SURGE_BASE_BP(10000)` 或 `> SURGE_CAP_BP(20000)` → `InvalidSurge`。
4. `now` 非有限数 → `ValueError`。
5. 写 `zones`：`INSERT INTO zones (zone, surge_bp, updated_at) VALUES (?, ?, ?) ON CONFLICT(zone) DO UPDATE SET surge_bp = excluded.surge_bp, updated_at = excluded.updated_at`，`commit()`。

要点：`bp == 10000` 合法（表示不溢价）；同一 zone 重复设置覆盖旧值并刷新 `updated_at = now`；未设置的 zone 在 `quote` 中按 `10000` 处理。

### 5.5 `create_coupon(conn, code, kind, value, min_fare_cents, max_discount_cents, expires_at=None) -> None`

判定顺序：
1. `(schema_version(conn) or 0) < 3` → `FeatureUnavailable`。
2. `code` 空白/非 `str` → `ValueError`。
3. `kind` 不在 `VALID_COUPON_KINDS` 或 `value` 不是 `_is_int` 或 `value <= 0` → `InvalidCoupon`。
4. `kind == "PCT"` 且 `value > 100` → `InvalidCoupon`（`PCT` 的 `value` 必须 1..100；`FIXED` 的 `value` 可大于 100）。
5. `min_fare_cents` 不是 `>= 0` 的 `int` → `InvalidCoupon`。
6. `max_discount_cents` 不是 `>= 0` 的 `int` → `InvalidCoupon`（`0` 表示不封顶）。
7. `expires_at` 非空且非有限数 → `ValueError`。
8. 插入 `coupons`（`used` 默认 0）；唯一约束冲突 → `DuplicateCoupon`；`commit()`。

### 5.6 `quote(conn, distance_m, duration_sec, zone, at, version=None, coupon_code=None) -> dict[str, int]`

判定顺序：
1. `distance_m` 不是 `_is_int` 或 `<= 0` 或 `> MAX_DISTANCE_M` → `InvalidDistance`。
2. `duration_sec` 不是 `_is_int` 或 `< 0` → `InvalidDuration`。
3. `zone` 空白/非 `str` → `ValueError`。
4. `at` 非有限数 → `ValueError`。
5. `current = schema_version(conn)`；`ver = current if version is None else version`；`ver` 为 `None`、不是 `_is_int` 或不在 `(1, 2, 3, 4)` → `UnknownVersion`。
6. `ver >= 3` 且 `current` 为 `None` 或 `< 3` → `FeatureUnavailable`（缺少 `zones`/`coupons` 表）。
7. `coupon_code is not None` 时：空白/非 `str` → `ValueError`；`ver < 3` → `FeatureUnavailable`。
8. 按下式计算。

**公式（逐字实现，整数运算）**

- `base_cents = BASE_FARE_CENTS = 800`
- `distance_cents = (distance_m * PER_KM_CENTS + 999) // 1000`（即 `ceil(distance_m * 200 / 1000)`）
- **v1**：`time_cents = 0`，`night_cents = 0`，`surge_cents = 0`，`discount_cents = 0`，`final_cents = 800 + distance_cents`（v1 不应用时长/夜间/溢价/优惠券/最低价）。
- **v2+**：`time_cents = ((duration_sec + 59) // 60) * PER_MIN_CENTS`（即 `ceil(duration_sec / 60) * 30`，`duration_sec == 0` 时为 0）；`subtotal = 800 + distance_cents + time_cents`；`hour = int((at % 86400) // 3600)`；`is_night = hour >= 23 or hour < 5`；`night_cents = (subtotal * 2000 + 5000) // 10000 if is_night else 0`（20% 四舍五入）。
- **v2**：`surge_cents = 0`，`discount_cents = 0`，`final_cents = subtotal + night_cents`（v2 不应用溢价/优惠券/最低价）。
- **v3/v4**：`surge_bp = zones[zone].surge_bp`（无记录时 `10000`）；`surge_cents = (subtotal * (surge_bp - 10000) + 5000) // 10000`；`pre = subtotal + night_cents + surge_cents`。注意溢价只乘 `subtotal`（不含 `night_cents`）。
- **v3/v4 有券时**（按以下优先级判定）：
  1. 查 `coupons`，无记录 → `UnknownCoupon`。
  2. `expires_at` 非空且 `expires_at < at` → `CouponExpired`（`expires_at == at` 允许）。
  3. `pre < min_fare_cents` → `CouponMinSpend`（`pre == min_fare_cents` 允许）。
  4. `used == 1` → `CouponUsed`。
  5. `raw = value`（`FIXED`）或 `raw = (pre * value + 50) // 100`（`PCT`，四舍五入到分）。
  6. `max_discount_cents > 0` 时 `raw = min(raw, max_discount_cents)`。
  7. `discount = max(0, raw)`。
- **v3/v4 最终价**：`final_cents = max(pre - discount, MIN_FARE_CENTS)`（无券时 `discount = 0`）；`discount_cents = max(0, pre - final_cents)`（最低价把 `final` 抬到 `pre` 之上时，`discount_cents` 记 0，不记负数）。

返回 dict 键序固定为：`version, base_cents, distance_cents, time_cents, night_cents, surge_cents, discount_cents, final_cents`。全部为 `int`。

要点：`quote` 是纯读函数，不写库、不开启事务、不核销优惠券；`quote` 不要求 `schema_version >= ver`（可对高版本 schema 计算旧版本价格），仅要求 `ver >= 3` 时 `zones`/`coupons` 表存在。

### 5.7 `create_ride(conn, ride_id, rider_id, driver_id, distance_m, duration_sec, zone, now, version=None, coupon_code=None, scheduled_at=None) -> int`

判定顺序：
1. `ride_id`、`rider_id`、`driver_id`、`zone` 任一空白/非 `str` → `ValueError`（按此顺序检查）。
2. `now` 非有限数 → `ValueError`。
3. `current = schema_version(conn)`；`current is None` → `UnknownVersion`。
4. `ver = current if version is None else version`；`ver` 不是 `_is_int` 或不在 `(1, 2, 3, 4)` → `UnknownVersion`。
5. `ver > current` → `FeatureUnavailable`。
6. `ride_id` 已存在 → `DuplicateRide`。
7. `scheduled_at is not None` 时：非有限数 → `ValueError`；`ver < 4` → `FeatureUnavailable`；`scheduled_at <= now` → `InvalidSchedule`（等于也非法）。
8. `at = scheduled_at if scheduled_at is not None else now`，调用 `quote(conn, distance_m, duration_sec, zone, at, version=ver, coupon_code=coupon_code)`（其全部异常原样抛出，包括 `InvalidDistance`/`InvalidDuration`/`FeatureUnavailable`/`UnknownCoupon`/`CouponExpired`/`CouponMinSpend`/`CouponUsed`）。
9. 写入 `rides` 一行并 `commit()`，返回 `final_cents`。

落库字段：
- `status = "SCHEDULED"`（`scheduled_at` 非空）否则 `"ONGOING"`；`pricing_version = ver`；`created_at = now`；`scheduled_at = scheduled_at`（nullable）；`coupon_code = coupon_code`（nullable）。
- `base_cents, distance_cents, time_cents, night_cents, surge_cents, discount_cents, final_cents` 取自 `quote` 结果。
- `completed_at`、`cancelled_at` 为 `NULL`；`cancel_fee_cents = 0`；`cancelled_by = NULL`。
- 预约单按 `scheduled_at` 时刻计算价格（夜间、溢价都以 `scheduled_at` 的小时为准），`created_at` 记录下单时刻 `now`。

要点：`create_ride` 只校验券可用（未过期、未核销、达门槛），**不核销**优惠券；券在 `complete_ride` 时才置 `used = 1`。

### 5.8 `complete_ride(conn, ride_id, now) -> int`

判定顺序：
1. `ride_id` 空白/非 `str` → `ValueError`。
2. `now` 非有限数 → `ValueError`。
3. 行程不存在 → `UnknownRide`。
4. `status not in ("ONGOING", "SCHEDULED")` → `RideStateError`。
5. `status == "SCHEDULED"` 且 `now < scheduled_at` → `TooEarly`（等于允许）。
6. 在同一 `SAVEPOINT sp_complete_ride` 内：
   - `UPDATE rides SET status = 'COMPLETED', completed_at = now WHERE ride_id = ?`；
   - `coupon_code` 非空时 `UPDATE coupons SET used = 1 WHERE code = ?`；
   - `pricing_version >= 4` 时 `INSERT OR IGNORE INTO driver_payouts (driver_id, ride_id, amount_cents, at) VALUES (driver_id, ride_id, final_cents * 80 // 100, now)`。
7. `commit()`，返回该行程的 `final_cents`。

要点：
- 分成 = `final_cents * DRIVER_SHARE_PCT // 100`（向下取整）；`pricing_version < 4` 的行程不写 `driver_payouts`。
- 幂等：`driver_payouts.ride_id` 唯一，`INSERT OR IGNORE` 保证同一行程不会写第二笔；但行程已 `COMPLETED` 后再次 `complete_ride` 会先因状态抛 `RideStateError`。
- 已完成或已取消的行程不可再完成。

### 5.9 `cancel_ride(conn, ride_id, by, now) -> int`

判定顺序：
1. `by not in ("RIDER", "DRIVER")` → `ValueError`（**先于**行程查询）。
2. `ride_id` 空白/非 `str` → `ValueError`。
3. `now` 非有限数 → `ValueError`。
4. 行程不存在 → `UnknownRide`。
5. `status not in ("ONGOING", "SCHEDULED")` → `RideStateError`。
6. 计算 `fee`：
   - `pricing_version < 4` → `fee = 0`（v4 之前无取消费）。
   - `by == "DRIVER"` → `fee = 0`。
   - `by == "RIDER"` 且 `status == "SCHEDULED"`：`scheduled_at - now >= 300.0` → `fee = 0`（**含等号**）；否则 `fee = 500`。
   - `by == "RIDER"` 且 `status == "ONGOING"`：`now - created_at <= 300.0` → `fee = 0`（**含等号**）；否则 `fee = 500`。
7. 在同一 `SAVEPOINT sp_cancel_ride` 内 `UPDATE rides SET status = 'CANCELLED', cancelled_at = now, cancel_fee_cents = fee, cancelled_by = by WHERE ride_id = ?`，`commit()`，返回 `fee`。

要点：取消**不核销**优惠券、**不写** `driver_payouts`、**不扣**任何余额；已完成的行程不可取消（`RideStateError`）；`scheduled_at` 为 `NULL` 的 `SCHEDULED` 行按需罚处理（`fee = 500`）；`now < created_at`（负 elapsed）时 `ONGOING` 处于 `<= 300` 区间，免罚。

### 5.10 `driver_earnings(conn, driver_id) -> dict[str, int]`

- `driver_id` 空白/非 `str` → `ValueError`。
- 只读；不写库、不开启事务。
- `schema_version(conn) is None` → `{"trips": 0, "gross_cents": 0, "share_cents": 0}`。
- `trips = COUNT(*) FROM rides WHERE driver_id = ? AND status = 'COMPLETED'`。
- `gross_cents = COALESCE(SUM(final_cents), 0)`，同一过滤条件（只统计 `COMPLETED` 行程）。
- `share_cents = COALESCE(SUM(amount_cents), 0) FROM driver_payouts WHERE driver_id = ?`（仅 `schema_version >= 4` 时查询 `driver_payouts`，否则 0；`driver_payouts` 只由 v4 的 `complete_ride` 写入）。
- 返回 dict 键序固定为 `trips, gross_cents, share_cents`，全部 `int`；未知司机返回全 0。

### 5.11 `compat_report(conn) -> dict[str, Any]`

- 只读；无参数校验。
- `schema_version(conn) is None` → `{"schema_version": None, "rides_by_version": {}, "rides_by_status": {}, "total_final_cents": 0}`。
- `rides_by_version = {str(pricing_version): count}`（`SELECT pricing_version, COUNT(*) FROM rides GROUP BY pricing_version`，键为字符串）。
- `rides_by_status = {str(status): count}`（`SELECT status, COUNT(*) FROM rides GROUP BY status`）。
- `total_final_cents = COALESCE(SUM(final_cents), 0)`，对 `rides` **全部状态**（含 `ONGOING`/`SCHEDULED`/`COMPLETED`/`CANCELLED`）求和；空表为 0。
- 返回 dict 键序固定为 `schema_version, rides_by_version, rides_by_status, total_final_cents`。

## 6. 事务、原子性与只读语义

- **`SAVEPOINT` 原子性**：`migrate`、`set_surge`、`create_coupon`、`create_ride`、`complete_ride`、`cancel_ride` 六个写接口的写入必须在 `SAVEPOINT sp_...` 内完成；成功时 `RELEASE SAVEPOINT` 后 `commit()`；捕获任何异常时 `ROLLBACK TO SAVEPOINT sp_...`、`RELEASE SAVEPOINT sp_...` 后**原样重抛**（不得吞异常、不得把异常类型换掉）。`create_coupon` 的唯一约束冲突须转换为 `DuplicateCoupon`。
- **失败零残留**：写接口因参数非法或数据库触发器 `RAISE(ABORT)` 失败后，各表内容必须与调用前完全一致（`SELECT *` 快照逐行相等），且 `conn.in_transaction` 为 `False`；排除故障后可重试成功。
- **调用方事务**：写接口在成功路径上会 `commit()`（包含调用方此前未提交的写入）；失败路径的 `ROLLBACK TO SAVEPOINT` 只回滚到本函数的保存点，调用方更早的未提交写入仍然保留（`in_transaction` 为 `True`）。
- **只读接口**（`schema_version`、`quote`、`driver_earnings`、`compat_report`）：调用前后 `conn.total_changes` 不变、`in_transaction` 为 `False`。
- **连接形态**：`row_factory = sqlite3.Row` 的连接必须全流程可用；同一单文件数据库的两个连接，在写连接 `commit()` 后读连接立即可见。
- **所有 SQL 参数化**：运行期值一律用 `?` 绑定；不得拼接 f-string。

## 7. 边界与舍入速查表

| 项 | 边界 / 规则 | 期望 |
|---|---|---|
| `distance_m` | `0`、负数、`2000001`、`True`、`1.5`、`"100"`、`NaN` | `InvalidDistance` |
| `distance_m` | `1`（里程费 1）、`1500`（300）、`2000000`（400000） | 合法 |
| `duration_sec` | `-1`、`True`、`1.0`、`NaN` | `InvalidDuration` |
| `duration_sec` | `0` → 0 分；`59`→30；`60`→30；`61`→60；`120`→60 | `time_cents = ceil(sec/60)*30` |
| 夜间时段 | `22:59:59` 白天；`23:00:00` 夜间；`04:59:59` 夜间；`05:00:00` 白天 | `hour >= 23 or hour < 5` |
| 负时间戳 | `at = -1`（`-1 % 86400 = 86399` → 23 点） | 夜间 |
| 夜间附加 | `(subtotal * 2000 + 5000) // 10000` | 例：1300→260；1204→241（进位）；1201→240（舍去） |
| `surge_bp` | `9999`、`20001`、`True`、`12000.0` | `InvalidSurge` |
| `surge_bp` | `10000`（不溢价）；`20000`（2 倍）；未登记区域默认 `10000` | 合法 |
| 溢价 | `(subtotal * (bp - 10000) + 5000) // 10000`，只乘 `subtotal` | 例：subtotal 2100、bp 12000 → 420；bp 10001、subtotal 1000 → 0 |
| 券参数 | `kind` 非 `FIXED`/`PCT`；`value <= 0`；`PCT` 且 `value > 100`；`min_fare_cents < 0`；`max_discount_cents < 0`；非 int / `bool` | `InvalidCoupon` |
| `expires_at` | `== at` 允许；`< at` → `CouponExpired`；`None` 永不过期 | |
| `min_fare_cents` | `pre == min` 允许；`pre < min` → `CouponMinSpend` | |
| `max_discount_cents` | `0` = 不封顶；`> 0` 时 `min(raw, max_discount_cents)` | |
| `PCT` 折扣 | `(pre * value + 50) // 100` | 例：pre 2100、10% → 210；pre 2105、10% → 211（210.5 进位） |
| 最低价 | 仅 v3/v4：`final = max(pre - discount, 1500)`；`discount_cents = max(0, pre - final)` | pre 1300、无券 → final 1500、discount_cents 0；pre 1600、券 300 → final 1500、discount_cents 100 |
| `scheduled_at` | `<= now` → `InvalidSchedule`（等于非法）；`v < 4` → `FeatureUnavailable`；非有限数 → `ValueError` | |
| `complete_ride` | `now == scheduled_at` 允许；`now = scheduled_at - 0.01` → `TooEarly` | |
| 取消（SCHEDULED，RIDER，v4） | `scheduled_at - now == 300.0` → 0；`299.99` → 500 | 含等号 |
| 取消（ONGOING，RIDER，v4） | `now - created_at == 300.0` → 0；`300.01` → 500 | 含等号 |
| 取消（DRIVER / v3 及以下） | 恒 0 | |
| 分成 | `final_cents * 80 // 100`（向下取整） | 例：1900→1520；1599→1279；1500→1200 |
| `migrate` | `target` 为 `0`、`5`、`True`、`1.5` → `UnknownVersion`；`target < current` → `MigrationRegression` | |
| `bool` | 任何位置 `True`/`False` 都不得当作 `1`/`0` | 见各接口 |
| `NaN`/`Inf` | 任何数值位置都不得进入比较或落库 | `ValueError`（数值型业务参数为对应业务异常） |

## 8. 工作示例（数值均可由公式手算复现）

设 `conn` 已 `migrate(conn, 4, 0.0)`，`NOON = 12 * 3600.0`。

1. **v1**：`quote(conn, 1500, 600, "Z", NOON, version=1)` → `distance_cents = (1500*200+999)//1000 = 300`，`final_cents = 1100`，其余附加 0。
2. **v2 白天**：`quote(conn, 1000, 61, "Z", NOON, version=2)` → `distance_cents = 200`，`time_cents = ((61+59)//60)*30 = 60`，`subtotal = 1060`，`night_cents = 0`，`final_cents = 1060`（无最低价）。
3. **v2 夜间**：`quote(conn, 1000, 600, "Z", 23 * 3600.0)` → `subtotal = 1300`，`night_cents = (1300000*2+5000)//10000 = 260`，`final_cents = 1560`。
4. **v3 溢价**：`set_surge(conn, "A", 12000, 1.0)` 后 `quote(conn, 5000, 600, "A", NOON)` → `distance_cents = 1000`，`time_cents = 300`，`subtotal = 2100`，`surge_cents = (2100*2000+5000)//10000 = 420`，`final_cents = 2520`；同参数 zone `"Z"` → `surge_cents = 0`；`set_surge(conn, "CAP", 20000, 1.0)` 时 `quote(conn, 5000, 600, "CAP", NOON)["final_cents"] = 4200`。
5. **最低价**：`quote(conn, 1000, 600, "Z", NOON)` → `pre = 1300` → `final_cents = 1500`，`discount_cents = 0`。
6. **优惠券**（`pre = 2100`，`quote(conn, 5000, 600, "Z", NOON)`）：
   - `FIXED 300, min 1000, max 500` → `discount_cents = 300`，`final_cents = 1800`；
   - `PCT 10, min 0, max 0` → `discount_cents = (2100*10+50)//100 = 210`，`final_cents = 1890`；
   - `PCT 50, min 0, max 500` → `min(1050, 500) = 500`，`final_cents = 1600`。
7. **券遇最低价**：`quote(conn, 1000, 600, "Z", NOON, coupon_code="FIX")`（FIX 为 FIXED 300，min 1000）→ `pre 1300` 达门槛，`1300-300 = 1000` → `final_cents = 1500`，`discount_cents = 0`。
8. **下单与完成**：`create_coupon(conn, "C1", "FIXED", 200, 0, 0, None)`；`create_ride(conn, "r1", "u1", "d1", 5000, 600, "Z", NOON, coupon_code="C1")` → `final_cents = 1900`（2100-200），行内 `status='ONGOING'`、`pricing_version=4`、`coupon_code='C1'`；`complete_ride(conn, "r1", NOON + 600.0)` → 1900，券 `used=1`，`driver_payouts` 一行 `1900*80//100 = 1520`；`driver_earnings(conn, "d1")` → `{"trips": 1, "gross_cents": 1900, "share_cents": 1520}`。
9. **预约锁价**：`create_ride(conn, "r1", "u1", "d1", 5000, 600, "Z", NOON, scheduled_at=23 * 3600.0)` → 按 23 点计价：`subtotal 2100` → `night 420` → `final 2520`，`status = 'SCHEDULED'`；`complete_ride(conn, "r1", 23*3600.0 - 1.0)` → `TooEarly`；`complete_ride(conn, "r1", 23*3600.0)` → 2520，分成 `2016`。
10. **取消**：`create_ride(conn, "r2", "u1", "d1", 5000, 600, "Z", 1000.0)`；`cancel_ride(conn, "r2", "RIDER", 1300.0)` → 0（300 秒含等号免罚）；若在 `1300.01` 取消 → 500；`by="DRIVER"` → 0；v3 行程恒 0。

## 9. 判分与交付物

判分命令：

```sh
HARBOR_WORKDIR=<submission> python3 -m pytest tests/test_outputs.py -v
```

判分内容（`tests/test_outputs.py`）：
1. **包级检查**：`task.yaml`（`format: harbor`、`id: 17145`、`grading.reference_must_pass/empty_must_fail: true`、`min_kill_rate: 1.0`）与目录布局；`milestones.json` 里程碑数 ≥ 5、显式 `edges` 与 `depends_on` 一致、DAG 无环、遥测 8 字段；`docs/run-telemetry.jsonl` 每个里程碑一行且 `exit_code == 0`；`docs/mutation_report.json`（`task_id: 17145`、全部变异体 `killed`、`kill_rate: 1.0`、`invalid: []`、每条含 `description`/`module`/`failed_tests`）；`docs/audit_record.json`（`model_trial` `completed/passed`、`anti_cheat` `passed` ≥ 5 项）；`docs/SOURCES.md` 与 `LICENSE` 授权关键词；`docs/PROVENANCE.md`；`environment/` 清单与 `check_env.py`；`.github/workflows/ci.yml`；`README.md` 的 AC 1:1 对照；`instruction.md` 符号/短语全覆盖；对照解安全（无夹具字面量泄漏、无网络/时钟/随机 import、无 f-string SQL、`bool` 与 `math.isfinite` 守卫、`SAVEPOINT`/`ROLLBACK TO SAVEPOINT`）。
2. **行为与边界**：§2–§8 的全部契约——迁移幂等与回归、版本门槛、v1/v2/v3/v4 计价公式、夜间/溢价/券/最低价边界、下单单据字段、完成与分成、取消规则、汇总、`CHECK` 约束、`SAVEPOINT` 触发器故障回滚、类型矩阵（`bool`/`NaN`/`Inf`/空白串/非 str）、异常优先级、只读零副作用、`sqlite3.Row`、多连接可见性。
3. **空提交必须失败**（`starter/` 的 `NotImplementedError` 桩）：`scripts/run.sh` 第 2 步验证。
4. **变异测试**：`scripts/mutation_check.py` 对参考解施加语义变异体，每个都必须被 `tests/test_outputs.py` 杀死（`kill_rate == 1.0`），结果写 `docs/mutation_report.json`。
5. **ruff / mypy 0**：`ruff check --force-exclude .` 与 `mypy solution/app`。
6. **一键复现**：`sh scripts/run.sh`（结构校验 → 空提交必失败 → 参考解注入 → 变异测试 → pytest -v → ruff → mypy），最后一行输出 `ALL GATES PASSED`，原样输出（绝对路径脱敏）写入 `docs/test-results.txt`。
7. **里程碑遥测回放**：`python3 scripts/run_milestones.py` 按拓扑序执行 6 个里程碑检查并写 `docs/run-telemetry.jsonl`（每行 8 个必填字段：`milestone_id, timestamp, started_at, finished_at, wait_ms, tokens_in, tokens_out, agent_turns`，另附 `check, exit_code, duration_ms, mode`）。

## 10. 交付物清单

- `app/ride_fare_evolution.py`：实现 §2–§8 全部接口与 SQLite 表结构（提交方工作目录下；`solution/app/ride_fare_evolution.py` 为参考解）。
- `starter/app/ride_fare_evolution.py`：空提交桩（`__getattr__` 抛 `NotImplementedError`，< 600 字节，不含任何参考符号）。
- `tests/test_outputs.py`：判分测试（包级检查 + 行为/边界/对抗测试，autouse 禁网夹具，确定性，无随机/时钟）。
- `scripts/run.sh`（100755）、`scripts/validate_structure.py`、`scripts/mutation_check.py`、`scripts/run_milestones.py`。
- `environment/`：`README.md`、`requirements-dev.txt`（`pytest`、`ruff`、`mypy`、`PyYAML`）、`check_env.py`（Python ≥ 3.12、SQLite ≥ 3.35、关键文件与开发工具自检，输出一行 JSON）。
- `docs/`：`SOURCES.md`、`PROVENANCE.md`、`audit_record.json`、`model-trial.md`、`anti-cheat-audit.md`、`dag.md`、`test-results.txt`、`mutation_report.json`、`run-telemetry.jsonl`。
- `task.yaml`、`instruction.md`、`milestones.json`、`README.md`、`pyproject.toml`、`LICENSE`、`.gitignore`、`.github/workflows/ci.yml`。
- `solution/solve.sh`（可执行，`solve.sh <workdir>` 把参考解复制到 `<workdir>/app/`）。
