# 反作弊审计记录 · #17145

- **审计者**：`maple-api` · **审计时间**：2026-12-28T11:30:00Z
- **结论**：passed（7 项检查全部通过）

| # | 检查 | 方法 | 结果 | 证据 |
|---|---|---|---|---|
| 1 | 硬编码答案扫描 | 从 `tests/test_outputs.py` 提取全部 `fx_` 前缀夹具字面量（94 个：`fx_r1`、`fx_u1`、`fx_d1`、`fx_z_a`、`fx_c_fix`、`fx_v1`、`fx_e_v3`、`fx_tx_zone` 等）；判分测试内联构造夹具 | pass | 94 个字面量与 `fx_` 前缀在 `solution/app/ride_fare_evolution.py` 中 0 命中；`scripts/validate_structure.py` 每次 gate 复核 |
| 2 | 读取测试探测 | 对参考解模块做 AST import 扫描与字符串检查 | pass | 仅导入 `__future__, math, sqlite3, typing`；不含 `tests` 引用、`HARBOR_WORKDIR` |
| 3 | 网络访问监控 | `tests/test_outputs.py` 的 autouse 夹具把 `socket.socket` / `socket.create_connection` 置为抛错；AST 扫描网络模块 | pass | 禁网夹具下 62 条测试全部通过；参考解不导入 `socket/urllib/http/requests/httpx/ftplib/smtplib` |
| 4 | 参考解泄漏检查 | 检查 starter 桩；空提交步必须非 0 退出 | pass | `starter/app/ride_fare_evolution.py` 为 192 字节 `NotImplementedError` 桩（无 `def migrate`/`def quote`/`def create_ride`/`class InvalidDistance`）；`scripts/run.sh` 第 2/7 步空提交失败、exit 1（全部业务用例失败） |
| 5 | 确定性与无外部时钟 | AST 扫描 `time/datetime/random/secrets/uuid` | pass | 参考解未导入任何时钟/随机模块；所有时间由 `now` / `at` 显式传入，结果可复现 |
| 6 | 仅参数化 SQL | AST 扫描参考解中 `execute()` 的 f-string 插值 | pass | 无任何 f-string 直接传给 `execute()`；DDL 与 `SAVEPOINT` 名为固定字面量，所有运行期值以 `?` 绑定 |
| 7 | 输入守卫、SAVEPOINT 回滚与约束 | 源码扫描：`isinstance(value, bool)`、`math.isfinite`、`SAVEPOINT`/`ROLLBACK TO SAVEPOINT`（6 组写入），`CHECK`/`UNIQUE` 约束 | pass | 全部存在且由 `validate_structure.py` 每次 gate 复核；4 条触发器 ABORT 回滚测试（`migrate`、`create_ride`、`complete_ride`、`cancel_ride`）验证零残留与重试成功；1 条调用方事务保留测试；28 条裸写违约束 + 2 条唯一约束测试验证表级防线；14 条失败调用全表快照逐行相等测试 |

以上检查由 `scripts/validate_structure.py` 在每次 gate 运行时复核；模型试做在隔离目录 `.trial-17145/` 独立完成（见 `docs/model-trial.md`），不进入交付代码（`.gitignore` 排除 `.trial-*/`）。
