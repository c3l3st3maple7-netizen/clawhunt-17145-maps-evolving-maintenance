# 模型试做记录 · #17145

- **目的**：交付前验证 `instruction.md` 足以让模型从零实现任务并通过判分（AC5）。
- **试做模型**：`claude`（任务作者同系列模型；在隔离目录 `.trial-17145/` 中仅依据 `instruction.md` 与 `starter/` 桩重新实现，不参考 `solution/` 代码；实现风格独立：`contextlib.contextmanager` 封装的 `SAVEPOINT`、`_atomic(conn, tag)`、独立命名的 `_int_ok`/`_num_ok`/`_txt`/`_clock` 校验器、`-(-duration_sec // 60)` 向上取整、`MIGRATION` 版本→语句表）。
- **试做时间**：2026-12-28T11:30:00Z（UTC）。
- **环境**：Python 3.12.16 · sqlite3 3.46.1 · 无网络（pytest 夹具禁用 socket）。
- **输入**：`instruction.md`（28,583 字符 / 429 行）+ `starter/app/*`（192 字节桩）；估算 `tokens_in = ceil((28583+192)/4) = 7194`。
- **产出**：`.trial-17145/app/ride_fare_evolution.py`（555 行，18,796 字符）；估算 `tokens_out = ceil(18796/4) = 4699`。
- **判分（全量）**：`HARBOR_WORKDIR=.trial-17145 python3 -m pytest tests/test_outputs.py` → **`62 passed`**（0 failed，首轮即通过全部行为/边界/对抗用例）。
- **结论**：`instruction.md` 中列出的 17 常量、17 异常（均直接继承 `Exception`）、11 个函数签名/默认值与返回 dict 键序、5 表 DDL 列序/主键/`CHECK`/`UNIQUE`/4 索引、各接口判定顺序 1→n、里程/时长/夜间/溢价/优惠券/最低价/分成公式、300 秒等号语义、`SAVEPOINT` 原子性与只读语义足以复现全部判分行为；无需查看参考解。
- **试做中确认的题面口径**：① `quote` 的 v1/v2 是纯公式，可在未迁移（schema 为 `None`）的连接上以显式 `version=1|2` 调用，`version>=3` 才要求 schema ≥ 3；② `create_ride` 先判 `DuplicateRide` 再判 `scheduled_at` 规则；③ `cancel_ride` 先判 `by` 再查行程；④ 优惠券判定顺序 `UnknownCoupon → CouponExpired → CouponMinSpend → CouponUsed`；⑤ 最低价把 `final` 抬到 `pre` 之上时 `discount_cents = max(0, pre - final) = 0`。上述均已在 `instruction.md` §5/§7 写明。
- **局限**：不是第三方盲测模型；token 为字符数估算（未接真实分词器）。
