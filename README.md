# Harbor 任务环境 · #17145 网约车计价多轮需求演进：里程计费→时长与夜间附加→高峰溢价与优惠券最低价→预约取消费与司机分成

- 类型：多轮需求演进的持续维护 · 领域：地图与出行 · 难度：expert · 超长程（Ultra Long Horizon）
- 环境：Python 3.12 + SQLite 单文件，无网络，无第三方运行时依赖
- 入口：`scripts/run.sh`（结构校验 → 空提交必失败 → 参考解全通过 → 变异测试 → ruff → mypy）

## 交付内容

- `task.yaml`：Harbor 任务定义（`format: harbor`，`reference_must_pass` / `empty_must_fail` / `min_kill_rate: 1.0`）
- `instruction.md`：完整任务说明（28,583 字符 / 429 行）：17 常量、17 异常、11 函数签名与返回键序、5 表 DDL（`CHECK`/`UNIQUE`）+ 4 索引、各接口判定顺序、里程/时长/夜间/溢价/优惠券/最低价/分成公式、边界速查表与 10 个数值示例
- `milestones.json` + `docs/dag.md`：6 个里程碑、依赖 DAG（6 条 `edges`）、每里程碑检查点与检查命令、遥测字段（开始/结束时间戳、`wait_ms`、`tokens_in/out`、`agent_turns`）
- `starter/`：空提交骨架（192 字节 `NotImplementedError` 桩）
- `solution/solve.sh` + `solution/app/ride_fare_evolution.py`：参考解（11 函数 / 17 异常 / 5 表 + 4 索引 / `SAVEPOINT` 原子性 / 类型守卫）
- `tests/test_outputs.py`：判分测试（62 条：14 条包级 + 48 条行为/边界/对抗，禁网夹具）
- `scripts/run.sh`：一键复现 gates（100755），输出 `ALL GATES PASSED` 并写 `docs/test-results.txt`
- `scripts/validate_structure.py`：结构 / DAG / 遥测 / 审计 / 变异 / 反作弊静态不变量复核
- `scripts/mutation_check.py`：语义变异测试（86 个变异体，写入 `docs/mutation_report.json`，记录每个变异体的失败用例）
- `scripts/run_milestones.py`：按拓扑序回放 6 个里程碑检查并写 `docs/run-telemetry.jsonl`
- `environment/`：`README.md`、`check_env.py`、`requirements-dev.txt`
- `docs/SOURCES.md`、`docs/PROVENANCE.md`、`docs/audit_record.json`、`docs/model-trial.md`、`docs/anti-cheat-audit.md`、`docs/dag.md`、`docs/mutation_report.json`、`docs/run-telemetry.jsonl`、`docs/test-results.txt`
- `LICENSE`、`.github/workflows/ci.yml`、`.gitignore`

## 验收标准（AC 1:1 对照）

| # | 客户验收标准 | 交付与证据 |
|---|---|---|
| 1 | 一个 Harbor 任务环境「地图与出行·多轮需求演进的持续维护」：任务说明、环境、参考解、判分测试齐全，环境可稳定复现 | `task.yaml`（`format: harbor`）、`instruction.md`（28,583 字符）、`environment/`（`check_env.py` 自检）、`solution/app/ride_fare_evolution.py`（参考解）、`tests/test_outputs.py`（62 条）、`scripts/run.sh` 一键复现 → `ALL GATES PASSED`（`docs/test-results.txt`） |
| 2 | 参考解通过判分，空提交不通过 | `scripts/run.sh` 步 2 空提交 exit 1（全部业务用例失败）；步 5 参考解 `62 passed`；`task.yaml` 的 `reference_must_pass: true` / `empty_must_fail: true` |
| 3 | 测试经变异测试验证并附结果 | `scripts/mutation_check.py` → `docs/mutation_report.json`：86 / 86 语义变异体 killed、`kill_rate: 1.0`（逐条记录 `description` 与 `failed_tests`） |
| 4 | 附里程碑拆解、依赖图、各里程碑检查点 | `milestones.json`（M1–M6 + `edges` 6 条 + `telemetry` 8 字段）、`docs/dag.md`（Mermaid 依赖图与检查点表）、`scripts/run_milestones.py` → `docs/run-telemetry.jsonl`（6 行全 exit 0） |
| 5 | 交付前完成一次模型试做与反作弊审计并附记录 | `docs/model-trial.md`（隔离目录 `.trial-17145/` 仅依据 `instruction.md` + `starter/` 从零实现 → 62 passed）、`docs/anti-cheat-audit.md`（7 项检查全部 pass）、`docs/audit_record.json`（`model_trial.status=completed/result=passed`、`anti_cheat.status=passed`） |
| 6 | 附来源与授权说明 | `docs/SOURCES.md`（原创声明、AI 训练与评测授权、无外部素材、依赖许可）、`docs/PROVENANCE.md`（构造与对抗性 QA 加固记录）、`LICENSE`（worldwide, perpetual, irrevocable, royalty-free；AI training and evaluation；modify；redistribute） |

## 复现

```sh
sh scripts/run.sh          # structure -> empty fails -> reference -> mutation -> pytest -> ruff -> mypy
python3 scripts/run_milestones.py   # milestone telemetry replay -> docs/run-telemetry.jsonl
```

`sh scripts/run.sh` 退出码 0 且输出 `ALL GATES PASSED` 表示环境可稳定复现；`docs/test-results.txt` 保存脱敏后的原样输出（`<workdir>` / `<task>`）。
