# 里程碑拆解与依赖图 · #17145 网约车计价多轮需求演进

## 依赖图（Mermaid）

```mermaid
graph TD
  M1["M1 环境与表结构骨架<br/>check_env.py + validate_structure.py"]
  M2["M2 v1→v4 迁移与 v1 里程计费<br/>pytest -k 'migrate or quote_v1 or version_gates'"]
  M3["M3 时长费与夜间附加<br/>pytest -k 'v2_time or v2_night or night'"]
  M4["M4 高峰溢价、优惠券与最低价<br/>pytest -k 'surge or coupon or floor'"]
  M5["M5 预约、取消费、分成与兼容报告<br/>pytest -k 'schedule or cancel_ride or complete_ride or payout or earnings or compat ...'"]
  M6["M6 判分测试、变异、审计与文档<br/>sh scripts/run.sh"]
  M1 --> M2
  M2 --> M3
  M3 --> M4
  M4 --> M5
  M4 --> M6
  M5 --> M6
```

## 里程碑与检查点

| 里程碑 | 依赖 | 检查点 | 检查命令 | 估算（分钟） |
|---|---|---|---|---|
| M1 环境与表结构骨架 | — | Python ≥ 3.12、SQLite ≥ 3.35、关键文件齐全；`validate_structure.py` 通过；v1 表结构（`schema_migrations` + `rides`）列序与 `CHECK` 约束、17 常量 / 17 异常 / 11 函数齐全、`init_db` 幂等且 `schema_version` 为 `None` | `python3 environment/check_env.py && python3 scripts/validate_structure.py && python3 -m pytest tests/test_outputs.py -k 'init_db or public_constants or migrate_v1 or schema_check or v1_schema' -q` | 90 |
| M2 v1→v4 迁移与 v1 里程计费 | M1 | 迁移幂等、`MigrationRegression`、`UnknownVersion`、空库 `None`、逐级与一次性迁移一致、缺口补齐不丢数据、迁移触发器故障原子回滚；v1 仅里程+起步价、距离向上取整、无最低价；`quote` 版本门槛（v1/v2 纯公式，v3+ 需 schema ≥ 3） | `python3 -m pytest tests/test_outputs.py -k 'migrate or quote_v1 or version_gates' -q` | 90 |
| M3 时长费与夜间附加 | M2 | 分钟向上取整（0/59/60/61/120/121 秒）、23/5 点 UTC 边界（22:59:59/23:00:00/04:59:59/05:00:00、负时间戳）、20% 夜间附加四舍五入（进位与舍去）、v1 不启用、v2 无最低价/无溢价 | `python3 -m pytest tests/test_outputs.py -k 'v2_time or v2_night or night' -q` | 90 |
| M4 高峰溢价、优惠券与最低价 | M3 | bp 10000..20000 上限与越界/类型守卫、溢价四舍五入且只乘 `subtotal`、FIXED/PCT 折扣与四舍五入、`max_discount` 封顶（0=不封顶）、`CouponExpired`/`CouponMinSpend`/`CouponUsed` 顺序与等号边界、1500 保底与 `discount_cents` 钳制 | `python3 -m pytest tests/test_outputs.py -k 'surge or coupon or floor' -q` | 90 |
| M5 预约、取消费、分成与兼容报告 | M4 | v<4 `FeatureUnavailable`、`scheduled_at<=now` `InvalidSchedule`、按预约时刻锁价、`TooEarly` 等号边界、300 秒等号边界与 500 取消费、DRIVER/v3 免罚、80% 分成与幂等写入、`driver_earnings`/`compat_report`、`SAVEPOINT` 回滚与事务语义 | `python3 -m pytest tests/test_outputs.py -k 'schedule or cancel_ride or complete_ride or payout or earnings or compat or end_to_end or row_factory or multi_connection or caller_transaction or failed_calls or readonly or read_only' -q` | 90 |
| M6 判分测试、变异、审计与文档 | M4, M5 | 空提交必失败、参考解 62 passed、86 个语义变异体 100% 被杀（kill_rate 1.0）、ruff/mypy 0、模型试做与反作弊审计 completed/passed、遥测 6/6 | `sh scripts/run.sh` | 150 |

依赖边（6 条）：M1→M2, M2→M3, M3→M4, M4→M5, M4→M6, M5→M6（与 `milestones.json` 的 `edges` 一致）。

## 遥测记录

`scripts/run_milestones.py` 按拓扑序回放每个里程碑的检查命令，并写出 `docs/run-telemetry.jsonl`；
每行包含 `milestone_id, timestamp, started_at, finished_at, wait_ms, tokens_in, tokens_out, agent_turns`
（另附 `check`, `exit_code`, `duration_ms`, `mode`）。回放为确定性 shell / pytest 工作，不调用 LLM，
因此 token 与 turn 计数为 0；`wait_ms` 记录检查前的外部等待（回放无等待，为 0）；
`started_at` / `finished_at` / `timestamp` 为真实 UTC 时间戳，`duration_ms` 为实测耗时。
