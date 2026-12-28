# 运行环境 · #17145 网约车计价多轮需求演进：里程计费→时长与夜间附加→高峰溢价与优惠券最低价→预约取消费与司机分成

- **运行时**：Python 3.12.x（开发/判分实测 Python 3.12.16），仅标准库 + `sqlite3`（SQLite 单文件数据库，实测 SQLite 3.46.1）；无第三方运行时依赖。
- **网络**：无网络访问（no network access；判分测试用 autouse 夹具禁用 `socket.socket` / `socket.create_connection`）。不需要任何账号、密钥、外网或付费服务，无需 GPU 或容器权限。
- **操作系统**：Linux / macOS（任意有 Python 3.12 + sqlite3 的系统）。金额统一为整数分（cents），时间戳统一为 Unix 秒（float）；时区无关；所有时间由调用方以 `now` / `at` 传入，实现不读取系统时钟或随机源。
- **存储**：SQLite（`:memory:` 或单文件），数据库连接由调用方传入；不使用临时文件、不读写环境变量。

## 开发/判分依赖（仅这些包）

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r environment/requirements-dev.txt
```

`environment/requirements-dev.txt` 列出 `pytest`、`ruff`、`mypy`、`PyYAML`（均为 MIT 系许可），仅在开发/判分阶段使用，不随被测模块导入。

## 自检

```sh
python3 environment/check_env.py
```

检查 Python 版本 ≥ 3.12、`sqlite3` 可用及其版本（≥ 3.35）、关键文件是否齐全、判分工具是否就绪。输出一行 JSON（`{"ok": true, ...}`），失败时退出 1。

## 一键复现 gates

```sh
sh scripts/run.sh
```

依次执行：版本信息 → 结构校验 → 空提交必失败 → 参考解注入 → 变异测试 → 参考解 pytest -v → ruff → mypy。
退出码 0 且最后一行输出 `ALL GATES PASSED` 表示环境可稳定复现；`docs/test-results.txt` 保存原样输出（绝对路径已脱敏为 `<workdir>` / `<task>`）。

## 里程碑遥测回放

```sh
python3 scripts/run_milestones.py
```

按拓扑序回放 6 个里程碑检查命令并写 `docs/run-telemetry.jsonl`（每行 8 个遥测字段 + `check` / `exit_code` / `duration_ms` / `mode`）。
