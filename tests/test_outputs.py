"""Grading tests for Harbor task #17145 (地图与出行 · 多轮需求演进的持续维护).

Covers the package-level acceptance criteria (AC1-AC6) and the full behavioural contract of
app/ride_fare_evolution.py: v1..v4 sequential idempotent migrations, distance / time / night
surge / zone surge / coupons / minimum fare pricing, scheduled rides, cancel-fee windows,
driver payout, earnings and compatibility report, CHECK constraints, SAVEPOINT rollback under
injected trigger failures, type guards (bool / NaN / Inf / blank strings), exception priority,
read-only semantics, sqlite3.Row and multi-connection visibility.
"""
from __future__ import annotations

import ast
import importlib
import inspect
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

TASK_ROOT = Path(__file__).resolve().parents[1]
WORKDIR = Path(os.environ.get("HARBOR_WORKDIR", TASK_ROOT / "solution")).resolve()
if str(WORKDIR) not in sys.path:
    sys.path.insert(0, str(WORKDIR))

rf: Any = importlib.import_module("app.ride_fare_evolution")

REQUIRED_FILES = (
    "task.yaml", "instruction.md", "milestones.json", "README.md", "pyproject.toml", "LICENSE",
    "starter/app/__init__.py", "starter/app/ride_fare_evolution.py",
    "solution/solve.sh", "solution/app/__init__.py", "solution/app/ride_fare_evolution.py",
    "tests/test_outputs.py", "scripts/run.sh", "scripts/validate_structure.py",
    "scripts/mutation_check.py", "scripts/run_milestones.py",
    "environment/README.md", "environment/requirements-dev.txt", "environment/check_env.py",
    "docs/SOURCES.md", "docs/PROVENANCE.md", "docs/audit_record.json", "docs/mutation_report.json",
    "docs/run-telemetry.jsonl", "docs/test-results.txt", "docs/dag.md",
    "docs/model-trial.md", "docs/anti-cheat-audit.md",
    ".github/workflows/ci.yml", ".gitignore",
)
TELEMETRY_FIELDS = ("milestone_id", "timestamp", "started_at", "finished_at",
                    "wait_ms", "tokens_in", "tokens_out", "agent_turns")
PUBLIC_SYMBOLS = (
    # constants
    "BASE_FARE_CENTS", "PER_KM_CENTS", "PER_MIN_CENTS", "NIGHT_SURCHARGE_BP", "NIGHT_START_HOUR",
    "NIGHT_END_HOUR", "MIN_FARE_CENTS", "SURGE_BASE_BP", "SURGE_CAP_BP", "CANCEL_FREE_WINDOW_SEC",
    "CANCEL_FEE_CENTS", "DRIVER_SHARE_PCT", "MAX_DISTANCE_M", "VALID_VERSIONS",
    "VALID_STATUSES", "VALID_CANCELLERS", "VALID_COUPON_KINDS",
    # exceptions
    "UnknownVersion", "MigrationRegression", "FeatureUnavailable", "InvalidDistance",
    "InvalidDuration", "InvalidSurge", "InvalidCoupon", "DuplicateCoupon", "UnknownCoupon",
    "CouponExpired", "CouponMinSpend", "CouponUsed", "DuplicateRide", "UnknownRide",
    "InvalidSchedule", "RideStateError", "TooEarly",
    # functions
    "init_db", "schema_version", "migrate", "set_surge", "create_coupon", "quote",
    "create_ride", "complete_ride", "cancel_ride", "driver_earnings", "compat_report",
    # tables / indexes / columns
    "schema_migrations", "rides", "zones", "coupons", "driver_payouts",
    "idx_rides_rider", "idx_rides_driver", "idx_coupons_used", "idx_payouts_driver",
    "applied_at", "ride_id", "rider_id", "driver_id", "zone", "distance_m", "duration_sec",
    "scheduled_at", "created_at", "completed_at", "cancelled_at", "status", "pricing_version",
    "base_cents", "distance_cents", "time_cents", "night_cents", "surge_cents", "discount_cents",
    "final_cents", "coupon_code", "cancel_fee_cents", "cancelled_by", "surge_bp", "updated_at",
    "kind", "value", "min_fare_cents", "max_discount_cents", "expires_at", "used", "payout_id",
    "amount_cents", "at",
    # statuses / literals / keys
    "ONGOING", "SCHEDULED", "COMPLETED", "CANCELLED", "RIDER", "DRIVER", "FIXED", "PCT",
    "gross_cents", "share_cents", "rides_by_version", "rides_by_status", "total_final_cents",
    "ride_fare_evolution",
)
INSTRUCTION_PHRASES = (
    "Python 3.12", "HARBOR_WORKDIR", "SQLite", "sqlite3", "参数化", "幂等", "SAVEPOINT",
    "ROLLBACK TO SAVEPOINT", "NaN", "Inf", "bool", "strip()", "CHECK", "CREATE TABLE IF NOT EXISTS",
    "CREATE INDEX IF NOT EXISTS", "PRAGMA table_info", "math.isfinite", "isinstance(value, bool)",
    "ON CONFLICT", "INSERT OR IGNORE", "in_transaction", "total_changes", "row_factory",
    "2000000", "1500", "200", "30", "2000", "10000", "20000", "300.0", "500", "80",
    "TooEarly", "MigrationRegression", "FeatureUnavailable", "CouponExpired", "CouponMinSpend",
    "CouponUsed", "UnknownCoupon", "InvalidSurge", "InvalidCoupon", "DuplicateCoupon",
    "InvalidSchedule", "RideStateError", "DuplicateRide", "UnknownRide", "UnknownVersion",
    "InvalidDistance", "InvalidDuration", "Migration", "Harbor",
)
FORBIDDEN_IMPORTS = {"socket", "urllib", "http", "requests", "httpx", "ftplib", "smtplib"}
NON_DETERMINISTIC_IMPORTS = {"time", "datetime", "random", "secrets", "uuid"}
GATE_RUN = os.environ.get("HARBOR_GATE_RUN") == "1"
BOOTSTRAP = os.environ.get("HARBOR_TELEMETRY_BOOTSTRAP") == "1"
MUTATION_RUN = os.environ.get("HARBOR_MUTATION_RUN") == "1"

NOON = 12 * 3600.0
NIGHT23 = 23 * 3600.0
EXPECTED_COLUMNS = {
    "schema_migrations": ["version", "applied_at"],
    "rides": ["ride_id", "rider_id", "driver_id", "zone", "distance_m", "duration_sec",
              "scheduled_at", "created_at", "completed_at", "cancelled_at", "status",
              "pricing_version", "base_cents", "distance_cents", "time_cents", "night_cents",
              "surge_cents", "discount_cents", "final_cents", "coupon_code", "cancel_fee_cents",
              "cancelled_by"],
    "zones": ["zone", "surge_bp", "updated_at"],
    "coupons": ["code", "kind", "value", "min_fare_cents", "max_discount_cents", "expires_at",
                "used"],
    "driver_payouts": ["payout_id", "driver_id", "ride_id", "amount_cents", "at"],
}
TABLE_NAMES = tuple(EXPECTED_COLUMNS)
QUOTE_KEYS = ["version", "base_cents", "distance_cents", "time_cents", "night_cents",
              "surge_cents", "discount_cents", "final_cents"]


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    def blocked(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("network is disabled for this Harbor task")

    monkeypatch.setattr(socket, "socket", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)


def _db(version: int = 0) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    rf.init_db(conn)
    if version:
        rf.migrate(conn, version, 0.0)
    return conn


def _count(conn: sqlite3.Connection, table: str) -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [str(r[1]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()]


def _indexes(conn: sqlite3.Connection) -> set[str]:
    return {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}


def _snapshot(conn: sqlite3.Connection) -> dict[str, list[tuple[Any, ...]]]:
    return {
        t: [tuple(row) for row in conn.execute(f"SELECT * FROM {t} ORDER BY rowid").fetchall()]
        for t in TABLE_NAMES
    }


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


# -- package-level checks (AC1 / AC3 / AC4 / AC5 / AC6) ----------------------
def test_task_yaml_and_layout() -> None:
    meta = yaml.safe_load((TASK_ROOT / "task.yaml").read_text(encoding="utf-8"))
    assert meta["format"] == "harbor"
    assert str(meta["id"]) == "17145"
    assert meta["grading"]["reference_must_pass"] is True
    assert meta["grading"]["empty_must_fail"] is True
    assert float(meta["grading"]["min_kill_rate"]) == 1.0
    for rel in REQUIRED_FILES:
        if (GATE_RUN or BOOTSTRAP) and rel in ("docs/test-results.txt", "docs/mutation_report.json",
                                               "docs/run-telemetry.jsonl"):
            continue
        assert (TASK_ROOT / rel).exists(), rel
    assert (os.stat(TASK_ROOT / "scripts" / "run.sh").st_mode & 0o777) == 0o755
    assert os.access(TASK_ROOT / "solution" / "solve.sh", os.X_OK)
    assert len((TASK_ROOT / "instruction.md").read_text(encoding="utf-8")) >= 8000
    assert (TASK_ROOT / "environment" / "README.md").read_text(encoding="utf-8").strip()


def test_milestones_dag() -> None:
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    nodes = {n["id"]: n for n in ms["milestones"]}
    assert len(nodes) >= 5
    assert {"M1", "M6"} <= set(nodes)
    for node in nodes.values():
        assert node["checkpoint"] and node["check"]
        assert all(dep in nodes for dep in node["depends_on"])
    derived_edges = {(dep, k) for k, v in nodes.items() for dep in v["depends_on"]}
    explicit_edges = {(e["from"], e["to"]) for e in ms["edges"]}
    assert explicit_edges == derived_edges, "edges must match depends_on"
    indeg = {k: len(v["depends_on"]) for k, v in nodes.items()}
    children: dict[str, list[str]] = {k: [] for k in nodes}
    for k, v in nodes.items():
        for dep in v["depends_on"]:
            children[dep].append(k)
    stack = [k for k, d in indeg.items() if d == 0]
    visited = 0
    while stack:
        cur = stack.pop()
        visited += 1
        for nxt in children[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                stack.append(nxt)
    assert visited == len(nodes)
    fields = " ".join(ms["telemetry"]["fields"]).lower()
    for need in ("milestone_id", "timestamp", "started_at", "finished_at", "wait_ms", "token"):
        assert need in fields, need
    assert ms["telemetry"]["log_path"] == "docs/run-telemetry.jsonl"


def test_telemetry_records() -> None:
    if MUTATION_RUN:
        return
    ms = json.loads((TASK_ROOT / "milestones.json").read_text(encoding="utf-8"))
    telemetry_path = TASK_ROOT / "docs" / "run-telemetry.jsonl"
    if (GATE_RUN or BOOTSTRAP) and not telemetry_path.exists():
        return
    lines = [json.loads(line) for line in telemetry_path.read_text(encoding="utf-8").splitlines()
             if line.strip()]
    ids = {m["id"] for m in ms["milestones"]}
    if not GATE_RUN and not BOOTSTRAP:
        assert len(lines) == len(ids)
        assert {row["milestone_id"] for row in lines} == ids
    for row in lines:
        for field in TELEMETRY_FIELDS:
            assert field in row, field
        for field in ("tokens_in", "tokens_out", "agent_turns"):
            assert isinstance(row[field], int) and row[field] >= 0
        assert isinstance(row["wait_ms"], int) and row["wait_ms"] >= 0
        assert datetime.fromisoformat(str(row["started_at"]).replace("Z", "+00:00"))
        assert datetime.fromisoformat(str(row["finished_at"]).replace("Z", "+00:00"))
        assert datetime.fromisoformat(str(row["timestamp"]).replace("Z", "+00:00"))
        assert isinstance(row.get("exit_code"), int)


def test_mutation_report() -> None:
    if MUTATION_RUN:
        return
    report = json.loads((TASK_ROOT / "docs" / "mutation_report.json").read_text(encoding="utf-8"))
    assert report["task_id"] == "17145"
    assert report["mutants"] >= 20
    assert report["killed"] == report["mutants"] and report["kill_rate"] == 1.0
    assert report.get("invalid") == []
    assert all(r["status"] == "killed" for r in report["results"])
    assert len({r["label"] for r in report["results"]}) == report["mutants"]
    assert all(r.get("description") and r.get("module") for r in report["results"])
    assert all(r.get("failed_tests") for r in report["results"])
    assert report.get("python", "").startswith("3.12")


def test_audit_record_schema() -> None:
    audit = json.loads((TASK_ROOT / "docs" / "audit_record.json").read_text(encoding="utf-8"))
    assert audit["task_id"] == "17145"
    trial = audit["model_trial"]
    assert trial["status"] == "completed"
    assert trial["result"] == "passed"
    assert trial["run_at"]
    assert trial["duration_sec"] > 0
    assert trial["tokens_in"] > 0 and trial["tokens_out"] > 0
    assert "passed" in trial["pytest"]
    assert trial.get("notes")
    anti = audit["anti_cheat"]
    assert anti["status"] == "passed"
    assert len(anti["checks"]) >= 5
    assert all(c["result"] == "pass" and c["method"] for c in anti["checks"])


def test_sources_license() -> None:
    text = (TASK_ROOT / "docs" / "SOURCES.md").read_text(encoding="utf-8")
    for kw in ("原创", "AI 训练", "授权", "许可", "不含任何真实生产数据"):
        assert kw in text, kw
    lic = (TASK_ROOT / "LICENSE").read_text(encoding="utf-8")
    for kw in ("AI", "training", "evaluation", "modify", "redistribute"):
        assert kw.lower() in lic.lower(), kw
    prov = (TASK_ROOT / "docs" / "PROVENANCE.md").read_text(encoding="utf-8")
    assert "17145" in prov and "原创" in prov


def test_instruction_documents_public_api() -> None:
    text = (TASK_ROOT / "instruction.md").read_text(encoding="utf-8")
    assert len(text) >= 8000
    for sym in PUBLIC_SYMBOLS:
        assert sym in text, sym
    for phrase in INSTRUCTION_PHRASES:
        assert phrase in text, phrase


def test_environment_manifest() -> None:
    readme = (TASK_ROOT / "environment" / "README.md").read_text(encoding="utf-8")
    req = (TASK_ROOT / "environment" / "requirements-dev.txt").read_text(encoding="utf-8")
    for kw in ("3.12", "无网络", "no network"):
        assert kw in readme, kw
    for pkg in ("pytest", "ruff", "mypy", "PyYAML"):
        assert pkg.lower() in req.lower(), pkg
    ci = (TASK_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "scripts/run.sh" in ci and "3.12" in ci and "run_milestones.py" in ci


def test_environment_self_check() -> None:
    proc = subprocess.run([sys.executable, "environment/check_env.py"], cwd=TASK_ROOT,
                          capture_output=True, text=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    info = json.loads(proc.stdout.strip().splitlines()[-1])
    assert info["ok"] is True
    assert info["python"].startswith("3.12")


def test_readme_documents_delivery() -> None:
    readme = (TASK_ROOT / "README.md").read_text(encoding="utf-8")
    assert "17145" in readme
    for n in range(1, 7):
        assert f"| {n} |" in readme, f"AC row {n} missing"
    assert "ALL GATES PASSED" in readme


def test_no_network_dependencies() -> None:
    modules = [p for p in (WORKDIR / "app").glob("*.py") if p.name != "__init__.py"]
    assert len(modules) >= 1
    for mod in modules:
        imports = _imports(mod)
        assert not imports & FORBIDDEN_IMPORTS, mod.name
        assert not imports & NON_DETERMINISTIC_IMPORTS, mod.name
        text = mod.read_text(encoding="utf-8")
        assert "HARBOR_WORKDIR" not in text, mod.name
        assert "import test" not in text, mod.name


def test_starter_is_stub() -> None:
    stub = (TASK_ROOT / "starter" / "app" / "ride_fare_evolution.py").read_text(encoding="utf-8")
    assert "NotImplementedError" in stub and len(stub) < 600
    for sym in ("def migrate", "def quote", "def create_ride", "class InvalidDistance"):
        assert sym not in stub, sym


def test_test_results_artifact() -> None:
    if GATE_RUN or BOOTSTRAP or MUTATION_RUN:
        return
    text = (TASK_ROOT / "docs" / "test-results.txt").read_text(encoding="utf-8")
    assert "ALL GATES PASSED" in text
    assert "passed" in text
    assert "/workspace" not in text and "bounty-work" not in text
    assert "FAIL:" not in text


def test_reference_module_safety() -> None:
    path = TASK_ROOT / "solution" / "app" / "ride_fare_evolution.py"
    text = path.read_text(encoding="utf-8")
    test_src = (TASK_ROOT / "tests" / "test_outputs.py").read_text(encoding="utf-8")
    fixtures = sorted(set(re.findall(r'"(fx_[A-Za-z0-9_]+)"', test_src)))
    assert len(fixtures) >= 20
    for literal in fixtures:
        assert literal not in text, literal
    assert "fx_" not in text
    for marker in ("ghp_", "github_pat_", "AKIA", "-----BEGIN", "PRIVATE KEY"):
        assert marker not in text, marker
    assert "isinstance(value, bool)" in text
    assert "math.isfinite" in text
    assert "SAVEPOINT" in text
    assert "ROLLBACK TO SAVEPOINT" in text
    assert "?" in text
    tree = ast.parse(text)
    for node in ast.walk(tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "execute" and node.args
                and isinstance(node.args[0], ast.JoinedStr)):
            raise AssertionError("solution interpolates an f-string into SQL")


# -- constants, exceptions, public surface -----------------------------------
def test_public_constants_and_surface() -> None:
    assert rf.BASE_FARE_CENTS == 800 and type(rf.BASE_FARE_CENTS) is int
    assert rf.PER_KM_CENTS == 200 and type(rf.PER_KM_CENTS) is int
    assert rf.PER_MIN_CENTS == 30 and type(rf.PER_MIN_CENTS) is int
    assert rf.NIGHT_SURCHARGE_BP == 2000 and type(rf.NIGHT_SURCHARGE_BP) is int
    assert rf.NIGHT_START_HOUR == 23 and type(rf.NIGHT_START_HOUR) is int
    assert rf.NIGHT_END_HOUR == 5 and type(rf.NIGHT_END_HOUR) is int
    assert rf.MIN_FARE_CENTS == 1500 and type(rf.MIN_FARE_CENTS) is int
    assert rf.SURGE_BASE_BP == 10000 and type(rf.SURGE_BASE_BP) is int
    assert rf.SURGE_CAP_BP == 20000 and type(rf.SURGE_CAP_BP) is int
    assert rf.CANCEL_FREE_WINDOW_SEC == 300.0 and isinstance(rf.CANCEL_FREE_WINDOW_SEC, float)
    assert rf.CANCEL_FEE_CENTS == 500 and type(rf.CANCEL_FEE_CENTS) is int
    assert rf.DRIVER_SHARE_PCT == 80 and type(rf.DRIVER_SHARE_PCT) is int
    assert rf.MAX_DISTANCE_M == 2000000 and type(rf.MAX_DISTANCE_M) is int
    assert rf.VALID_VERSIONS == (1, 2, 3, 4)
    assert rf.VALID_STATUSES == ("ONGOING", "SCHEDULED", "COMPLETED", "CANCELLED")
    assert rf.VALID_CANCELLERS == ("RIDER", "DRIVER")
    assert rf.VALID_COUPON_KINDS == ("FIXED", "PCT")
    for exc in (rf.UnknownVersion, rf.MigrationRegression, rf.FeatureUnavailable,
                rf.InvalidDistance, rf.InvalidDuration, rf.InvalidSurge, rf.InvalidCoupon,
                rf.DuplicateCoupon, rf.UnknownCoupon, rf.CouponExpired, rf.CouponMinSpend,
                rf.CouponUsed, rf.DuplicateRide, rf.UnknownRide, rf.InvalidSchedule,
                rf.RideStateError, rf.TooEarly):
        assert issubclass(exc, Exception)
        assert exc.__bases__ == (Exception,)
        assert not issubclass(exc, ValueError)
    for fn in ("init_db", "schema_version", "migrate", "set_surge", "create_coupon", "quote",
               "create_ride", "complete_ride", "cancel_ride", "driver_earnings", "compat_report"):
        assert callable(getattr(rf, fn)), fn
    assert list(inspect.signature(rf.migrate).parameters) == ["conn", "target", "now"]
    assert list(inspect.signature(rf.set_surge).parameters) == ["conn", "zone", "bp", "now"]
    assert list(inspect.signature(rf.create_coupon).parameters) == [
        "conn", "code", "kind", "value", "min_fare_cents", "max_discount_cents", "expires_at"]
    assert inspect.signature(rf.create_coupon).parameters["expires_at"].default is None
    assert list(inspect.signature(rf.quote).parameters) == [
        "conn", "distance_m", "duration_sec", "zone", "at", "version", "coupon_code"]
    assert inspect.signature(rf.quote).parameters["version"].default is None
    assert inspect.signature(rf.quote).parameters["coupon_code"].default is None
    assert list(inspect.signature(rf.create_ride).parameters) == [
        "conn", "ride_id", "rider_id", "driver_id", "distance_m", "duration_sec", "zone",
        "now", "version", "coupon_code", "scheduled_at"]
    for name in ("version", "coupon_code", "scheduled_at"):
        assert inspect.signature(rf.create_ride).parameters[name].default is None, name
    assert list(inspect.signature(rf.complete_ride).parameters) == ["conn", "ride_id", "now"]
    assert list(inspect.signature(rf.cancel_ride).parameters) == ["conn", "ride_id", "by", "now"]
    assert list(inspect.signature(rf.driver_earnings).parameters) == ["conn", "driver_id"]
    assert list(inspect.signature(rf.compat_report).parameters) == ["conn"]


# -- schema / migrations -----------------------------------------------------
def test_init_db_only_control_table_and_version_none() -> None:
    conn = sqlite3.connect(":memory:")
    assert rf.schema_version(conn) is None
    rf.init_db(conn)
    tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert tables == {"schema_migrations"}
    assert rf.schema_version(conn) is None
    assert _count(conn, "schema_migrations") == 0
    rf.init_db(conn)
    assert rf.schema_version(conn) is None


def test_migrate_v1_schema_columns() -> None:
    conn = sqlite3.connect(":memory:")
    assert rf.migrate(conn, 1, 5.0) == 1
    tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert tables == {"schema_migrations", "rides"}
    assert _columns(conn, "schema_migrations") == EXPECTED_COLUMNS["schema_migrations"]
    assert _columns(conn, "rides") == EXPECTED_COLUMNS["rides"]
    assert rf.schema_version(conn) == 1
    rows = conn.execute("SELECT version, applied_at FROM schema_migrations").fetchall()
    assert rows == [(1, 5.0)]


def test_migrate_v4_full_schema_columns_and_indexes() -> None:
    conn = _db(4)
    tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert set(EXPECTED_COLUMNS) <= tables
    for table, cols in EXPECTED_COLUMNS.items():
        assert _columns(conn, table) == cols, table
    assert {"idx_rides_rider", "idx_rides_driver", "idx_coupons_used", "idx_payouts_driver"} <= _indexes(conn)
    rows = conn.execute("SELECT version, applied_at FROM schema_migrations ORDER BY version").fetchall()
    assert rows == [(1, 0.0), (2, 0.0), (3, 0.0), (4, 0.0)]
    assert rf.schema_version(conn) == 4


def test_migrate_stepwise_matches_single_shot() -> None:
    step = sqlite3.connect(":memory:")
    assert rf.migrate(step, 2, 10.0) == 2
    rows = step.execute("SELECT version, applied_at FROM schema_migrations ORDER BY version").fetchall()
    assert rows == [(1, 10.0), (2, 10.0)]
    assert rf.migrate(step, 2, 11.0) == 2
    assert step.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 2
    rows = step.execute("SELECT version, applied_at FROM schema_migrations ORDER BY version").fetchall()
    assert rows == [(1, 10.0), (2, 10.0)]  # idempotent: applied_at untouched
    assert rf.migrate(step, 4, 12.0) == 4
    rows = step.execute("SELECT version, applied_at FROM schema_migrations ORDER BY version").fetchall()
    assert rows == [(1, 10.0), (2, 10.0), (3, 12.0), (4, 12.0)]
    single = _db(4)
    assert _indexes(step) == _indexes(single)


def test_migrate_validation_and_regression() -> None:
    conn = _db()
    with pytest.raises(rf.UnknownVersion):
        rf.migrate(conn, 0, 0.0)
    with pytest.raises(rf.UnknownVersion):
        rf.migrate(conn, 5, 0.0)
    with pytest.raises(rf.UnknownVersion):
        rf.migrate(conn, True, 0.0)
    with pytest.raises(rf.UnknownVersion):
        rf.migrate(conn, 2.0, 0.0)
    with pytest.raises(ValueError):
        rf.migrate(conn, 1, float("nan"))
    with pytest.raises(ValueError):
        rf.migrate(conn, 1, float("inf"))
    with pytest.raises(ValueError):
        rf.migrate(conn, 1, True)
    assert rf.schema_version(conn) is None
    assert rf.migrate(conn, 3, 12.0) == 3
    with pytest.raises(rf.MigrationRegression):
        rf.migrate(conn, 2, 13.0)
    assert rf.schema_version(conn) == 3
    assert rf.migrate(conn, 4, 14.0) == 4
    assert _count(conn, "schema_migrations") == 4


def test_migrate_gap_is_filled_without_data_loss() -> None:
    conn = _db(2)
    rf.create_ride(conn, "fx_gap_r1", "fx_gap_u1", "fx_gap_d1", 1000, 0, "fx_gap_z", NOON)
    conn.execute("DELETE FROM schema_migrations WHERE version = 1")
    conn.commit()
    assert rf.schema_version(conn) == 2
    assert rf.migrate(conn, 4, 50.0) == 4
    rows = conn.execute("SELECT version, applied_at FROM schema_migrations ORDER BY version").fetchall()
    assert rows == [(1, 50.0), (2, 0.0), (3, 50.0), (4, 50.0)]
    assert conn.execute("SELECT final_cents FROM rides WHERE ride_id = 'fx_gap_r1'").fetchone()[0] == 1000


def test_migrate_is_atomic_on_failure() -> None:
    conn = sqlite3.connect(":memory:")
    rf.init_db(conn)
    conn.execute("CREATE TRIGGER fx_trg_mig BEFORE INSERT ON schema_migrations "
                 "BEGIN SELECT RAISE(ABORT, 'injected migration failure'); END")
    conn.commit()
    with pytest.raises(sqlite3.IntegrityError):
        rf.migrate(conn, 2, 10.0)
    tables = {str(r[0]) for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert "rides" not in tables
    assert rf.schema_version(conn) is None
    assert not conn.in_transaction
    conn.execute("DROP TRIGGER fx_trg_mig")
    assert rf.migrate(conn, 2, 11.0) == 2
    assert rf.schema_version(conn) == 2
    assert _count(conn, "schema_migrations") == 2


def test_schema_check_constraints_reject_bad_raw_rows() -> None:
    conn = _db(4)
    ride_cols = ("ride_id, rider_id, driver_id, zone, distance_m, duration_sec, created_at, status, "
                 "pricing_version, base_cents, distance_cents, time_cents, night_cents, surge_cents, "
                 "discount_cents, final_cents")
    good_ride = ("'fx_b_ok'", "'fx_u'", "'fx_d'", "'fx_z'", "1000", "0", "0.0", "'ONGOING'", "1",
                 "800", "200", "0", "0", "0", "0", "1000")
    bad: list[tuple[str, tuple[Any, ...]]] = [
        ("INSERT INTO schema_migrations (version, applied_at) VALUES (5, 0.0)", ()),
        ("INSERT INTO schema_migrations (version, applied_at) VALUES (0, 0.0)", ()),
        ("INSERT INTO schema_migrations (version, applied_at) VALUES (1, NULL)", ()),
        # rides
        (f"INSERT INTO rides ({ride_cols}) VALUES ("
         + ", ".join(("'   '" if i == 0 else v) for i, v in enumerate(good_ride)) + ")", ()),
        (f"INSERT INTO rides ({ride_cols}) VALUES ('fx_b_r2', "
         "'   ', 'fx_d', 'fx_z', 1000, 0, 0.0, 'ONGOING', 1, 800, 200, 0, 0, 0, 0, 1000)", ()),
        (f"INSERT INTO rides ({ride_cols}) VALUES ('fx_b_r3', 'fx_u', 'fx_d', 'fx_z', 0, 0, 0.0, "
         "'ONGOING', 1, 800, 200, 0, 0, 0, 0, 1000)", ()),
        (f"INSERT INTO rides ({ride_cols}) VALUES ('fx_b_r4', 'fx_u', 'fx_d', 'fx_z', 2000001, 0, 0.0, "
         "'ONGOING', 1, 800, 200, 0, 0, 0, 0, 1000)", ()),
        (f"INSERT INTO rides ({ride_cols}) VALUES ('fx_b_r5', 'fx_u', 'fx_d', 'fx_z', 1000, -1, 0.0, "
         "'ONGOING', 1, 800, 200, 0, 0, 0, 0, 1000)", ()),
        (f"INSERT INTO rides ({ride_cols}) VALUES ('fx_b_r6', 'fx_u', 'fx_d', 'fx_z', 1000, 0, 0.0, "
         "'BUSY', 1, 800, 200, 0, 0, 0, 0, 1000)", ()),
        (f"INSERT INTO rides ({ride_cols}) VALUES ('fx_b_r7', 'fx_u', 'fx_d', 'fx_z', 1000, 0, 0.0, "
         "'ONGOING', 5, 800, 200, 0, 0, 0, 0, 1000)", ()),
        (f"INSERT INTO rides ({ride_cols}) VALUES ('fx_b_r8', 'fx_u', 'fx_d', 'fx_z', 1000, 0, 0.0, "
         "'ONGOING', 1, -1, 200, 0, 0, 0, 0, 1000)", ()),
        (f"INSERT INTO rides ({ride_cols}, cancel_fee_cents) VALUES ('fx_b_r9', 'fx_u', 'fx_d', 'fx_z', "
         "1000, 0, 0.0, 'ONGOING', 1, 800, 200, 0, 0, 0, 0, 1000, -1)", ()),
        (f"INSERT INTO rides ({ride_cols}, cancelled_by) VALUES ('fx_b_r10', 'fx_u', 'fx_d', 'fx_z', "
         "1000, 0, 0.0, 'ONGOING', 1, 800, 200, 0, 0, 0, 0, 1000, 'ALIEN')", ()),
        # zones
        ("INSERT INTO zones (zone, surge_bp, updated_at) VALUES ('  ', 12000, 0.0)", ()),
        ("INSERT INTO zones (zone, surge_bp, updated_at) VALUES ('fx_b_z1', 9999, 0.0)", ()),
        ("INSERT INTO zones (zone, surge_bp, updated_at) VALUES ('fx_b_z2', 20001, 0.0)", ()),
        ("INSERT INTO zones (zone, surge_bp, updated_at) VALUES ('fx_b_z3', 12000, NULL)", ()),
        # coupons
        ("INSERT INTO coupons (code, kind, value, min_fare_cents, max_discount_cents) "
         "VALUES ('   ', 'FIXED', 100, 0, 0)", ()),
        ("INSERT INTO coupons (code, kind, value, min_fare_cents, max_discount_cents) "
         "VALUES ('fx_b_c1', 'RATE', 100, 0, 0)", ()),
        ("INSERT INTO coupons (code, kind, value, min_fare_cents, max_discount_cents) "
         "VALUES ('fx_b_c2', 'FIXED', 0, 0, 0)", ()),
        ("INSERT INTO coupons (code, kind, value, min_fare_cents, max_discount_cents) "
         "VALUES ('fx_b_c3', 'PCT', 101, 0, 0)", ()),
        ("INSERT INTO coupons (code, kind, value, min_fare_cents, max_discount_cents) "
         "VALUES ('fx_b_c4', 'FIXED', 100, -1, 0)", ()),
        ("INSERT INTO coupons (code, kind, value, min_fare_cents, max_discount_cents) "
         "VALUES ('fx_b_c5', 'FIXED', 100, 0, -1)", ()),
        ("INSERT INTO coupons (code, kind, value, min_fare_cents, max_discount_cents, used) "
         "VALUES ('fx_b_c6', 'FIXED', 100, 0, 0, 2)", ()),
        # driver_payouts
        ("INSERT INTO driver_payouts (driver_id, ride_id, amount_cents, at) "
         "VALUES ('  ', 'fx_b_r1', 100, 0.0)", ()),
        ("INSERT INTO driver_payouts (driver_id, ride_id, amount_cents, at) "
         "VALUES ('fx_d', 'fx_b_p1', -1, 0.0)", ()),
        ("INSERT INTO driver_payouts (driver_id, ride_id, amount_cents, at) "
         "VALUES ('fx_d', 'fx_b_p2', 100, NULL)", ()),
        ("INSERT INTO driver_payouts (driver_id, ride_id, amount_cents, at) "
         "VALUES ('fx_d', '   ', 100, 0.0)", ()),
    ]
    for sql, params in bad:
        with pytest.raises(sqlite3.IntegrityError, match="."):
            conn.execute(sql, params)
    # valid raw baseline row still inserts, and driver_payouts.ride_id is UNIQUE
    conn.execute(f"INSERT INTO rides ({ride_cols}) VALUES "
                 "('fx_b_ok', 'fx_u', 'fx_d', 'fx_z', 1000, 0, 0.0, 'ONGOING', 1, "
                 "800, 200, 0, 0, 0, 0, 1000)")
    conn.execute("INSERT INTO driver_payouts (driver_id, ride_id, amount_cents, at) "
                 "VALUES ('fx_d', 'fx_b_ok', 100, 0.0)")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO driver_payouts (driver_id, ride_id, amount_cents, at) "
                     "VALUES ('fx_d', 'fx_b_ok', 100, 0.0)")
    conn.rollback()


# -- quote: version gates, v1, v2 -------------------------------------------
def test_quote_version_gates_and_empty_schema() -> None:
    empty = _db()
    with pytest.raises(rf.UnknownVersion):
        rf.quote(empty, 1000, 60, "fx_z", NOON)
    # v1/v2 pricing is a pure formula with no table dependency; v3+ needs schema >= 3
    assert rf.quote(empty, 1000, 60, "fx_z", NOON, version=1)["final_cents"] == 1000
    assert rf.quote(empty, 1000, 60, "fx_z", NOON, version=2)["final_cents"] == 1030
    with pytest.raises(rf.FeatureUnavailable):
        rf.quote(empty, 1000, 60, "fx_z", NOON, version=3)
    c1 = _db(1)
    assert rf.quote(c1, 1000, 60, "fx_z", NOON)["version"] == 1
    assert rf.quote(c1, 1000, 60, "fx_z", NOON, version=2)["version"] == 2
    c2 = _db(2)
    assert rf.quote(c2, 1000, 60, "fx_z", NOON, version=2)["version"] == 2
    with pytest.raises(rf.FeatureUnavailable):
        rf.quote(c2, 1000, 60, "fx_z", NOON, version=3)
    with pytest.raises(rf.FeatureUnavailable):
        rf.quote(c2, 1000, 60, "fx_z", NOON, version=2, coupon_code="fx_c")
    with pytest.raises(rf.UnknownVersion):
        rf.quote(c2, 1000, 60, "fx_z", NOON, version=5)
    with pytest.raises(rf.UnknownVersion):
        rf.quote(c2, 1000, 60, "fx_z", NOON, version=0)
    with pytest.raises(rf.UnknownVersion):
        rf.quote(c2, 1000, 60, "fx_z", NOON, version=True)
    with pytest.raises(rf.UnknownVersion):
        rf.quote(c2, 1000, 60, "fx_z", NOON, version=2.0)


def test_quote_v1_distance_only() -> None:
    conn = _db(4)
    with pytest.raises(rf.InvalidDistance):
        rf.quote(conn, 0, 60, "fx_z", NOON, version=1)
    with pytest.raises(rf.InvalidDistance):
        rf.quote(conn, -5, 60, "fx_z", NOON, version=1)
    with pytest.raises(rf.InvalidDistance):
        rf.quote(conn, 2_000_001, 60, "fx_z", NOON, version=1)
    with pytest.raises(rf.InvalidDuration):
        rf.quote(conn, 1000, -1, "fx_z", NOON, version=1)
    q = rf.quote(conn, 1000, 600, "fx_z", NIGHT23, version=1)
    assert q == {"version": 1, "base_cents": 800, "distance_cents": 200, "time_cents": 0,
                 "night_cents": 0, "surge_cents": 0, "discount_cents": 0, "final_cents": 1000}
    assert list(q.keys()) == QUOTE_KEYS
    assert type(q["version"]) is int and all(type(v) is int for v in q.values())


def test_quote_v1_distance_rounding_edges() -> None:
    conn = _db(1)
    assert rf.quote(conn, 1, 0, "fx_z", NOON)["distance_cents"] == 1
    assert rf.quote(conn, 5, 0, "fx_z", NOON)["distance_cents"] == 1
    assert rf.quote(conn, 1500, 0, "fx_z", NOON)["distance_cents"] == 300
    assert rf.quote(conn, 1501, 0, "fx_z", NOON)["distance_cents"] == 301
    assert rf.quote(conn, 2_000_000, 0, "fx_z", NOON)["final_cents"] == 400800
    assert rf.quote(conn, 1000, 0, "fx_z", NOON)["final_cents"] == 1000  # v1 has no min-fare floor


def test_quote_v2_time_rounding_and_no_floor() -> None:
    conn = _db(2)
    q = rf.quote(conn, 1000, 600, "fx_z", NOON)
    assert (q["version"], q["time_cents"], q["night_cents"], q["final_cents"]) == (2, 300, 0, 1300)
    assert q["surge_cents"] == 0 and q["discount_cents"] == 0
    assert rf.quote(conn, 1000, 0, "fx_z", NOON)["time_cents"] == 0
    assert rf.quote(conn, 1000, 59, "fx_z", NOON)["time_cents"] == 30
    assert rf.quote(conn, 1000, 60, "fx_z", NOON)["time_cents"] == 30
    assert rf.quote(conn, 1000, 61, "fx_z", NOON)["time_cents"] == 60
    assert rf.quote(conn, 1000, 120, "fx_z", NOON)["time_cents"] == 60
    assert rf.quote(conn, 1000, 121, "fx_z", NOON)["time_cents"] == 90
    assert rf.quote(conn, 1000, 0, "fx_z", NOON)["final_cents"] == 1000  # v2 has no min-fare floor


def test_quote_v2_night_boundaries() -> None:
    conn = _db(2)
    assert rf.quote(conn, 1000, 600, "fx_z", 22 * 3600.0 + 3599.0)["night_cents"] == 0
    night = rf.quote(conn, 1000, 600, "fx_z", NIGHT23)
    assert night["night_cents"] == (1300 * 2000 + 5000) // 10000 == 260
    assert night["final_cents"] == 1560
    assert rf.quote(conn, 1000, 600, "fx_z", 23 * 3600.0 + 3599.0)["night_cents"] == 260
    assert rf.quote(conn, 1000, 600, "fx_z", 4 * 3600.0 + 3599.0)["night_cents"] == 260
    assert rf.quote(conn, 1000, 600, "fx_z", 5 * 3600.0)["night_cents"] == 0
    assert rf.quote(conn, 1000, 600, "fx_z", -1.0)["night_cents"] == 260  # -1 % 86400 -> 23:59:59
    assert rf.quote(conn, 1000, 600, "fx_z", NIGHT23 + 86400.0)["night_cents"] == 260
    assert rf.quote(conn, 1000, 600, "fx_z", NOON + 86400.0)["night_cents"] == 0


def test_quote_v2_night_rounding() -> None:
    conn = _db(2)
    # distance 516 -> distance_cents 104, subtotal 1204 -> 240.8 -> 241 (rounds up)
    up = rf.quote(conn, 516, 600, "fx_z", NIGHT23)
    assert up["distance_cents"] == 104 and up["night_cents"] == (1204 * 2000 + 5000) // 10000 == 241
    # distance 501 -> distance_cents 101, subtotal 1201 -> 240.2 -> 240 (rounds down)
    down = rf.quote(conn, 501, 600, "fx_z", NIGHT23)
    assert down["distance_cents"] == 101 and down["night_cents"] == (1201 * 2000 + 5000) // 10000 == 240
    assert up["final_cents"] == 1204 + 241 == 1445


# -- quote: v3 surge, coupons, min fare --------------------------------------
def test_set_surge_validation_and_upsert() -> None:
    old = _db(2)
    with pytest.raises(rf.FeatureUnavailable):
        rf.set_surge(old, "fx_z_a", 12000, 1.0)
    conn = _db(3)
    with pytest.raises(rf.InvalidSurge):
        rf.set_surge(conn, "fx_z_a", 9999, 1.0)
    with pytest.raises(rf.InvalidSurge):
        rf.set_surge(conn, "fx_z_a", 20001, 1.0)
    with pytest.raises(rf.InvalidSurge):
        rf.set_surge(conn, "fx_z_a", True, 1.0)
    with pytest.raises(rf.InvalidSurge):
        rf.set_surge(conn, "fx_z_a", 12000.0, 1.0)
    with pytest.raises(ValueError):
        rf.set_surge(conn, "   ", 11000, 1.0)
    with pytest.raises(ValueError):
        rf.set_surge(conn, None, 11000, 1.0)
    with pytest.raises(ValueError):
        rf.set_surge(conn, "fx_z_a", 11000, float("nan"))
    assert _count(conn, "zones") == 0
    rf.set_surge(conn, "fx_z_a", 10000, 1.0)
    assert conn.execute("SELECT surge_bp, updated_at FROM zones WHERE zone = 'fx_z_a'").fetchone() == (10000, 1.0)
    rf.set_surge(conn, "fx_z_a", 12000, 2.0)
    assert conn.execute("SELECT surge_bp, updated_at FROM zones WHERE zone = 'fx_z_a'").fetchone() == (12000, 2.0)
    rf.set_surge(conn, "fx_z_cap", 20000, 3.0)
    assert _count(conn, "zones") == 2


def test_quote_v3_surge_math() -> None:
    conn = _db(3)
    rf.set_surge(conn, "fx_z_a", 12000, 1.0)
    rf.set_surge(conn, "fx_z_cap", 20000, 1.0)
    q = rf.quote(conn, 5000, 600, "fx_z_a", NOON)
    assert q["distance_cents"] == 1000 and q["time_cents"] == 300 and q["surge_cents"] == 420
    assert q["night_cents"] == 0 and q["final_cents"] == 2520 and q["discount_cents"] == 0
    assert rf.quote(conn, 5000, 600, "fx_z_default", NOON)["surge_cents"] == 0
    assert rf.quote(conn, 5000, 600, "fx_z_cap", NOON)["final_cents"] == 4200
    # surge multiplies subtotal only, night is added on top
    night = rf.quote(conn, 5000, 600, "fx_z_a", NIGHT23)
    assert night["night_cents"] == 420 and night["surge_cents"] == 420
    assert night["final_cents"] == 2100 + 420 + 420 == 2940


def test_quote_v3_surge_rounding_edges() -> None:
    conn = _db(3)
    # subtotal 1000 (distance 1000, time 0), bp 10001 -> (1000*1+5000)//10000 = 0
    rf.set_surge(conn, "fx_z_tiny", 10001, 1.0)
    q = rf.quote(conn, 1000, 0, "fx_z_tiny", NOON)
    assert q["surge_cents"] == 0 and q["final_cents"] == 1500
    # subtotal 1010 -> distance_cents 210 (distance 1050), bp 10500 -> 50.5 -> 51
    rf.set_surge(conn, "fx_z_half", 10500, 1.0)
    q2 = rf.quote(conn, 1050, 0, "fx_z_half", NOON)
    assert q2["distance_cents"] == 210 and q2["surge_cents"] == (1010 * 500 + 5000) // 10000 == 51
    # subtotal 1001 (distance 1001 -> 201, time 0) -> 50.05 -> 50
    rf.set_surge(conn, "fx_z_lo", 10500, 1.0)
    q3 = rf.quote(conn, 1001, 0, "fx_z_lo", NOON)
    assert q3["distance_cents"] == 201 and q3["surge_cents"] == (1001 * 500 + 5000) // 10000 == 50


def test_quote_v3_floor_without_coupon() -> None:
    conn = _db(3)
    floor = rf.quote(conn, 1000, 600, "fx_z", NOON)
    assert floor["final_cents"] == 1500 and floor["discount_cents"] == 0
    assert floor["surge_cents"] == 0 and floor["night_cents"] == 0
    # night pushes pre above the floor: 1300 + 260 = 1560
    assert rf.quote(conn, 1000, 600, "fx_z", NIGHT23)["final_cents"] == 1560


def test_create_coupon_validation() -> None:
    old = _db(2)
    with pytest.raises(rf.FeatureUnavailable):
        rf.create_coupon(old, "fx_c1", "FIXED", 100, 0, 0, None)
    conn = _db(3)
    with pytest.raises(rf.InvalidCoupon):
        rf.create_coupon(conn, "fx_c1", "RATE", 10, 0, 0, None)
    with pytest.raises(rf.InvalidCoupon):
        rf.create_coupon(conn, "fx_c1", "PCT", 101, 0, 0, None)
    with pytest.raises(rf.InvalidCoupon):
        rf.create_coupon(conn, "fx_c1", "PCT", 0, 0, 0, None)
    with pytest.raises(rf.InvalidCoupon):
        rf.create_coupon(conn, "fx_c1", "FIXED", 0, 0, 0, None)
    with pytest.raises(rf.InvalidCoupon):
        rf.create_coupon(conn, "fx_c1", "FIXED", True, 0, 0, None)
    with pytest.raises(rf.InvalidCoupon):
        rf.create_coupon(conn, "fx_c1", "FIXED", 100.0, 0, 0, None)
    with pytest.raises(rf.InvalidCoupon):
        rf.create_coupon(conn, "fx_c1", "FIXED", 10, -1, 0, None)
    with pytest.raises(rf.InvalidCoupon):
        rf.create_coupon(conn, "fx_c1", "FIXED", 10, 0, -1, None)
    with pytest.raises(rf.InvalidCoupon):
        rf.create_coupon(conn, "fx_c1", "FIXED", 10, True, 0, None)
    with pytest.raises(ValueError):
        rf.create_coupon(conn, "   ", "FIXED", 10, 0, 0, None)
    with pytest.raises(ValueError):
        rf.create_coupon(conn, None, "FIXED", 10, 0, 0, None)
    with pytest.raises(ValueError):
        rf.create_coupon(conn, "fx_c1", "FIXED", 10, 0, 0, float("nan"))
    with pytest.raises(ValueError):
        rf.create_coupon(conn, "fx_c1", "FIXED", 10, 0, 0, float("inf"))
    assert _count(conn, "coupons") == 0
    rf.create_coupon(conn, "fx_c_ok1", "PCT", 100, 0, 0, None)
    rf.create_coupon(conn, "fx_c_ok2", "FIXED", 100000, 0, 0, None)
    rf.create_coupon(conn, "fx_c_ok3", "FIXED", 1, 0, 0, 50000.0)
    with pytest.raises(rf.DuplicateCoupon):
        rf.create_coupon(conn, "fx_c_ok1", "PCT", 10, 0, 0, None)
    row = conn.execute("SELECT kind, value, min_fare_cents, max_discount_cents, expires_at, used "
                       "FROM coupons WHERE code = 'fx_c_ok1'").fetchone()
    assert row == ("PCT", 100, 0, 0, None, 0)


def test_quote_coupon_fixed_pct_and_cap() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c_fix", "FIXED", 300, 1000, 500, None)
    rf.create_coupon(conn, "fx_c_p10", "PCT", 10, 0, 0, None)
    rf.create_coupon(conn, "fx_c_p50cap", "PCT", 50, 0, 500, None)
    rf.create_coupon(conn, "fx_c_fixcap", "FIXED", 800, 0, 200, None)
    base = rf.quote(conn, 5000, 600, "fx_z", NOON)
    assert base["final_cents"] == 2100
    fix = rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="fx_c_fix")
    assert fix["discount_cents"] == 300 and fix["final_cents"] == 1800
    p10 = rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="fx_c_p10")
    assert p10["discount_cents"] == (2100 * 10 + 50) // 100 == 210 and p10["final_cents"] == 1890
    cap = rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="fx_c_p50cap")
    assert cap["discount_cents"] == 500 and cap["final_cents"] == 1600
    fixcap = rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="fx_c_fixcap")
    assert fixcap["discount_cents"] == 200 and fixcap["final_cents"] == 1900
    # a coupon is never consumed by quote
    assert conn.execute("SELECT used FROM coupons WHERE code = 'fx_c_fix'").fetchone()[0] == 0


def test_quote_coupon_pct_rounding() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c_p10", "PCT", 10, 0, 0, None)
    rf.create_coupon(conn, "fx_c_p100", "PCT", 100, 0, 0, None)
    # pre 2105 (distance 5025 -> 1005, time 300): 10% = 210.5 -> 211
    q = rf.quote(conn, 5025, 600, "fx_z", NOON, coupon_code="fx_c_p10")
    assert q["final_cents"] == 1894 and q["discount_cents"] == (2105 * 10 + 50) // 100 == 211
    # pre 2095 (distance 4972 -> 995, time 300): 10% = 209.5 -> 210
    q2 = rf.quote(conn, 4972, 600, "fx_z", NOON, coupon_code="fx_c_p10")
    assert q2["final_cents"] == 1885 and q2["discount_cents"] == (2095 * 10 + 50) // 100 == 210
    # 100% coupon clamps at the minimum fare floor
    q3 = rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="fx_c_p100")
    assert q3["final_cents"] == 1500 and q3["discount_cents"] == 2100 - 1500 == 600


def test_quote_coupon_expiry_and_min_spend_boundaries() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c_exp", "FIXED", 100, 0, 0, 50000.0)
    assert rf.quote(conn, 5000, 600, "fx_z", 50000.0, coupon_code="fx_c_exp")["final_cents"] == 2000
    with pytest.raises(rf.CouponExpired):
        rf.quote(conn, 5000, 600, "fx_z", 50000.01, coupon_code="fx_c_exp")
    assert rf.quote(conn, 5000, 600, "fx_z", 49999.99, coupon_code="fx_c_exp")["final_cents"] == 2000
    rf.create_coupon(conn, "fx_c_min", "FIXED", 100, 2100, 0, None)
    assert rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="fx_c_min")["final_cents"] == 2000
    rf.create_coupon(conn, "fx_c_min_hi", "FIXED", 100, 2101, 0, None)
    with pytest.raises(rf.CouponMinSpend):
        rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="fx_c_min_hi")
    with pytest.raises(rf.UnknownCoupon):
        rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="fx_c_nope")


def test_quote_coupon_priority_order() -> None:
    conn = _db(4)
    # expired beats min-spend and used
    rf.create_coupon(conn, "fx_c_allbad", "FIXED", 100, 99999, 0, 100.0)
    conn.execute("UPDATE coupons SET used = 1 WHERE code = 'fx_c_allbad'")
    conn.commit()
    with pytest.raises(rf.CouponExpired):
        rf.quote(conn, 5000, 600, "fx_z", 200.0, coupon_code="fx_c_allbad")
    # min-spend beats used
    rf.create_coupon(conn, "fx_c_minused", "FIXED", 100, 99999, 0, None)
    conn.execute("UPDATE coupons SET used = 1 WHERE code = 'fx_c_minused'")
    conn.commit()
    with pytest.raises(rf.CouponMinSpend):
        rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="fx_c_minused")
    # used coupon within spend/expiry -> CouponUsed
    rf.create_coupon(conn, "fx_c_used", "FIXED", 100, 0, 0, None)
    conn.execute("UPDATE coupons SET used = 1 WHERE code = 'fx_c_used'")
    conn.commit()
    with pytest.raises(rf.CouponUsed):
        rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="fx_c_used")
    # unknown coupon wins over everything (coupon missing entirely)
    with pytest.raises(rf.UnknownCoupon):
        rf.quote(conn, 5000, 600, "fx_z", 200.0, coupon_code="fx_c_ghost")
    # blank coupon code is ValueError
    with pytest.raises(ValueError):
        rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code="  ")
    with pytest.raises(ValueError):
        rf.quote(conn, 5000, 600, "fx_z", NOON, coupon_code=123)


def test_quote_coupon_v3_requires_and_floor_clamp() -> None:
    conn3 = _db(3)
    rf.create_coupon(conn3, "fx_c_fix", "FIXED", 300, 1000, 500, None)
    rf.create_coupon(conn3, "fx_c_big", "FIXED", 5000, 0, 0, None)
    floor = rf.quote(conn3, 1000, 600, "fx_z", NOON, coupon_code="fx_c_fix")
    assert floor["final_cents"] == 1500 and floor["discount_cents"] == 0
    # pre 1600 (distance 2500 -> 500, time 300) minus 300 = 1300 -> floored to 1500; discount = 100
    mid = rf.quote(conn3, 2500, 600, "fx_z", NOON, coupon_code="fx_c_fix")
    assert mid["final_cents"] == 1500 and mid["discount_cents"] == 1600 - 1500 == 100
    big = rf.quote(conn3, 2500, 600, "fx_z", NOON, coupon_code="fx_c_big")
    assert big["final_cents"] == 1500 and big["discount_cents"] == 100
    # no floor in v2 even with version override on a v3 schema, and coupons blocked below v3
    with pytest.raises(rf.FeatureUnavailable):
        rf.quote(conn3, 1000, 600, "fx_z", NOON, version=2, coupon_code="fx_c_fix")


def test_quote_is_read_only() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c_ro", "FIXED", 100, 0, 0, None)
    rf.set_surge(conn, "fx_z_ro", 12000, 1.0)
    before = conn.total_changes
    rf.quote(conn, 5000, 600, "fx_z_ro", NOON, coupon_code="fx_c_ro")
    rf.schema_version(conn)
    rf.compat_report(conn)
    rf.driver_earnings(conn, "fx_d_ro")
    assert conn.total_changes == before
    assert not conn.in_transaction


# -- create_ride -------------------------------------------------------------
def test_create_ride_ongoing_persists_all_fields() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c_ride", "FIXED", 200, 0, 0, None)
    final = rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, coupon_code="fx_c_ride")
    assert final == 1900
    row = conn.execute(
        "SELECT ride_id, rider_id, driver_id, zone, distance_m, duration_sec, scheduled_at, "
        "created_at, completed_at, cancelled_at, status, pricing_version, base_cents, "
        "distance_cents, time_cents, night_cents, surge_cents, discount_cents, final_cents, "
        "coupon_code, cancel_fee_cents, cancelled_by FROM rides WHERE ride_id = 'fx_r1'"
    ).fetchone()
    assert row == ("fx_r1", "fx_u1", "fx_d1", "fx_z", 5000, 600, None, NOON, None, None,
                   "ONGOING", 4, 800, 1000, 300, 0, 0, 200, 1900, "fx_c_ride", 0, None)
    assert conn.execute("SELECT used FROM coupons WHERE code = 'fx_c_ride'").fetchone()[0] == 0


def test_create_ride_duplicate_and_version_errors() -> None:
    conn = _db(4)
    assert rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON) == 1500
    with pytest.raises(rf.DuplicateRide):
        rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)
    with pytest.raises(rf.DuplicateRide):
        rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 0, 0, "fx_z", NOON)  # duplicate wins over distance
    with pytest.raises(rf.UnknownVersion):
        rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, version=5)
    with pytest.raises(rf.UnknownVersion):
        rf.create_ride(conn, "fx_r2", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, version=0)
    with pytest.raises(rf.UnknownVersion):
        rf.create_ride(conn, "fx_r2", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, version=True)
    with pytest.raises(ValueError):
        rf.create_ride(conn, "   ", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, version=9)
    with pytest.raises(ValueError):
        rf.create_ride(conn, "fx_r2", "fx_u1", "fx_d1", 1000, 0, "fx_z", float("nan"))
    with pytest.raises(ValueError):
        rf.create_ride(conn, "fx_r2", "fx_u1", "  ", "fx_d1", 1000, 0, "fx_z", NOON)
    empty = sqlite3.connect(":memory:")
    with pytest.raises(rf.UnknownVersion):
        rf.create_ride(empty, "fx_r1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)
    with pytest.raises(rf.UnknownVersion):
        rf.create_ride(empty, "fx_r1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, version=4)
    c3 = _db(3)
    with pytest.raises(rf.FeatureUnavailable):
        rf.create_ride(c3, "fx_r3", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, version=4)


def test_create_ride_schedule_rules_and_locked_price() -> None:
    conn = _db(4)
    scheduled = NIGHT23
    final = rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, scheduled_at=scheduled)
    assert final == 2100 + (2100 * 2000 + 5000) // 10000 == 2520  # night applies at scheduled time
    row = conn.execute("SELECT status, scheduled_at, created_at FROM rides WHERE ride_id = 'fx_r1'").fetchone()
    assert row == ("SCHEDULED", scheduled, NOON)
    with pytest.raises(rf.InvalidSchedule):
        rf.create_ride(conn, "fx_r2", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, scheduled_at=NOON)
    with pytest.raises(rf.InvalidSchedule):
        rf.create_ride(conn, "fx_r2", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, scheduled_at=NOON - 1.0)
    with pytest.raises(ValueError):
        rf.create_ride(conn, "fx_r2", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, scheduled_at=float("nan"))
    with pytest.raises(ValueError):
        rf.create_ride(conn, "fx_r2", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, scheduled_at=True)
    assert _count(conn, "rides") == 1
    old = _db(3)
    with pytest.raises(rf.FeatureUnavailable):
        rf.create_ride(old, "fx_r1", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, scheduled_at=NOON + 1000.0)
    # on a v4 schema, a legacy v3 pricing ride cannot be scheduled; duplicate still wins
    rf.create_ride(conn, "fx_r3", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, version=3)
    with pytest.raises(rf.FeatureUnavailable):
        rf.create_ride(conn, "fx_r4", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, version=3,
                       scheduled_at=NOON + 1000.0)
    with pytest.raises(rf.DuplicateRide):
        rf.create_ride(conn, "fx_r3", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, version=3,
                       scheduled_at=NOON + 1000.0)


def test_create_ride_legacy_versions_pricing() -> None:
    conn = _db(4)
    assert rf.create_ride(conn, "fx_v1", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON, version=1) == 1000
    assert rf.create_ride(conn, "fx_v2", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON, version=2) == 1300
    assert rf.create_ride(conn, "fx_v3", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON, version=3) == 1500
    assert rf.create_ride(conn, "fx_v4", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON, version=4) == 1500
    rows = conn.execute("SELECT ride_id, pricing_version, final_cents FROM rides ORDER BY ride_id").fetchall()
    assert rows == [("fx_v1", 1, 1000), ("fx_v2", 2, 1300), ("fx_v3", 3, 1500), ("fx_v4", 4, 1500)]
    # default version = current schema (4) and a v1 pricing ride on a v1 schema
    c1 = _db(1)
    assert rf.create_ride(c1, "fx_v1a", "fx_u1", "fx_d1", 1500, 600, "fx_z", NOON) == 1100
    assert c1.execute("SELECT pricing_version, time_cents, night_cents FROM rides").fetchone() == (1, 0, 0)


def test_create_ride_atomic_on_trigger_failure() -> None:
    conn = _db(4)
    conn.execute("CREATE TRIGGER fx_trg_ride BEFORE INSERT ON rides "
                 "BEGIN SELECT RAISE(ABORT, 'injected ride failure'); END")
    conn.commit()
    before = _snapshot(conn)
    with pytest.raises(sqlite3.IntegrityError):
        rf.create_ride(conn, "fx_t_r1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)
    assert _snapshot(conn) == before
    assert not conn.in_transaction
    conn.execute("DROP TRIGGER fx_trg_ride")
    assert rf.create_ride(conn, "fx_t_r1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON) == 1500


# -- complete_ride -----------------------------------------------------------
def test_complete_ride_coupon_payout_and_earnings() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c1", "FIXED", 200, 0, 0, None)
    assert rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, coupon_code="fx_c1") == 1900
    assert rf.complete_ride(conn, "fx_r1", NOON + 600.0) == 1900
    row = conn.execute("SELECT status, completed_at FROM rides WHERE ride_id = 'fx_r1'").fetchone()
    assert row == ("COMPLETED", NOON + 600.0)
    assert conn.execute("SELECT used FROM coupons WHERE code = 'fx_c1'").fetchone()[0] == 1
    payout = conn.execute("SELECT driver_id, ride_id, amount_cents, at FROM driver_payouts").fetchall()
    assert payout == [("fx_d1", "fx_r1", 1900 * 80 // 100, NOON + 600.0)]
    with pytest.raises(rf.RideStateError):
        rf.complete_ride(conn, "fx_r1", NOON + 700.0)
    with pytest.raises(rf.CouponUsed):
        rf.create_ride(conn, "fx_r2", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, coupon_code="fx_c1")
    earn = rf.driver_earnings(conn, "fx_d1")
    assert earn == {"trips": 1, "gross_cents": 1900, "share_cents": 1520}
    assert list(earn.keys()) == ["trips", "gross_cents", "share_cents"]
    assert rf.driver_earnings(conn, "fx_ghost") == {"trips": 0, "gross_cents": 0, "share_cents": 0}
    with pytest.raises(rf.UnknownRide):
        rf.complete_ride(conn, "fx_ghost", 0.0)
    with pytest.raises(rf.UnknownRide):
        rf.complete_ride(conn, "fx_ghost", 1.0)
    with pytest.raises(ValueError):
        rf.complete_ride(conn, "fx_ghost", float("nan"))
    with pytest.raises(ValueError):
        rf.complete_ride(conn, "   ", 1.0)


def test_complete_ride_scheduled_too_early_boundary() -> None:
    conn = _db(4)
    scheduled = NIGHT23
    rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, scheduled_at=scheduled)
    with pytest.raises(rf.TooEarly):
        rf.complete_ride(conn, "fx_r1", scheduled - 0.01)
    assert conn.execute("SELECT status, completed_at FROM rides WHERE ride_id = 'fx_r1'").fetchone() == (
        "SCHEDULED", None)
    assert _count(conn, "driver_payouts") == 0
    assert rf.complete_ride(conn, "fx_r1", scheduled) == 2520
    assert conn.execute("SELECT amount_cents FROM driver_payouts WHERE ride_id = 'fx_r1'").fetchone()[0] == 2016


def test_complete_ride_v3_no_payout_and_v1_v2_share_zero() -> None:
    conn = _db(4)
    rf.create_ride(conn, "fx_v3r", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, version=3)
    assert rf.complete_ride(conn, "fx_v3r", NOON + 10.0) == 2100
    assert _count(conn, "driver_payouts") == 0
    earn = rf.driver_earnings(conn, "fx_d1")
    assert earn == {"trips": 1, "gross_cents": 2100, "share_cents": 0}
    old = _db(3)
    rf.create_ride(old, "fx_v3r", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON)
    assert rf.complete_ride(old, "fx_v3r", NOON + 10.0) == 2100
    assert rf.driver_earnings(old, "fx_d1") == {"trips": 1, "gross_cents": 2100, "share_cents": 0}


def test_complete_ride_payout_floor_and_idempotent_insert() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c_floor", "FIXED", 300, 0, 0, None)
    # pre 1899 (distance 3995 -> 799, time 300) - 300 = 1599; payout 1599*80//100 = 1279
    assert rf.create_ride(conn, "fx_r_f", "fx_u1", "fx_d1", 3995, 600, "fx_z", NOON,
                          coupon_code="fx_c_floor") == 1599
    assert rf.complete_ride(conn, "fx_r_f", NOON + 5.0) == 1599
    assert conn.execute("SELECT amount_cents FROM driver_payouts WHERE ride_id = 'fx_r_f'").fetchone()[0] == 1279
    # a pre-existing payout row for the ride is kept (INSERT OR IGNORE, UNIQUE ride_id)
    rf.create_ride(conn, "fx_r_i", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)
    conn.execute("INSERT INTO driver_payouts (driver_id, ride_id, amount_cents, at) "
                 "VALUES ('fx_d1', 'fx_r_i', 7, 1.0)")
    conn.commit()
    rf.complete_ride(conn, "fx_r_i", NOON + 5.0)
    rows = conn.execute("SELECT amount_cents FROM driver_payouts WHERE ride_id = 'fx_r_i'").fetchall()
    assert rows == [(7,)]
    assert rf.driver_earnings(conn, "fx_d1")["share_cents"] == 1279 + 7


def test_complete_ride_atomic_rollback() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c1", "FIXED", 200, 0, 0, None)
    rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, coupon_code="fx_c1")
    conn.execute("CREATE TRIGGER fx_trg_payout BEFORE INSERT ON driver_payouts "
                 "BEGIN SELECT RAISE(ABORT, 'injected payout failure'); END")
    conn.commit()
    before = _snapshot(conn)
    with pytest.raises(sqlite3.IntegrityError):
        rf.complete_ride(conn, "fx_r1", NOON + 10.0)
    assert conn.execute("SELECT status, completed_at FROM rides WHERE ride_id = 'fx_r1'").fetchone() == (
        "ONGOING", None)
    assert conn.execute("SELECT used FROM coupons WHERE code = 'fx_c1'").fetchone()[0] == 0
    assert _snapshot(conn) == before
    assert not conn.in_transaction
    conn.execute("DROP TRIGGER fx_trg_payout")
    assert rf.complete_ride(conn, "fx_r1", NOON + 10.0) == 1900
    assert conn.execute("SELECT used FROM coupons WHERE code = 'fx_c1'").fetchone()[0] == 1
    assert _count(conn, "driver_payouts") == 1


# -- cancel_ride -------------------------------------------------------------
def test_cancel_ride_rules_by_version_and_window() -> None:
    conn = _db(4)
    rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 5000, 600, "fx_z", 1000.0)
    assert rf.cancel_ride(conn, "fx_r1", "RIDER", 1300.0) == 0  # elapsed == 300 -> free
    row = conn.execute("SELECT status, cancelled_at, cancel_fee_cents, cancelled_by FROM rides "
                       "WHERE ride_id = 'fx_r1'").fetchone()
    assert row == ("CANCELLED", 1300.0, 0, "RIDER")
    rf.create_ride(conn, "fx_r2", "fx_u1", "fx_d1", 5000, 600, "fx_z", 2000.0)
    assert rf.cancel_ride(conn, "fx_r2", "RIDER", 2300.01) == 500
    assert conn.execute("SELECT cancel_fee_cents FROM rides WHERE ride_id = 'fx_r2'").fetchone()[0] == 500
    rf.create_ride(conn, "fx_r3", "fx_u1", "fx_d1", 5000, 600, "fx_z", 3000.0)
    assert rf.cancel_ride(conn, "fx_r3", "DRIVER", 99999.0) == 0
    assert conn.execute("SELECT cancelled_by FROM rides WHERE ride_id = 'fx_r3'").fetchone()[0] == "DRIVER"
    rf.create_ride(conn, "fx_r4", "fx_u1", "fx_d1", 5000, 600, "fx_z", 1000.0, scheduled_at=50000.0)
    assert rf.cancel_ride(conn, "fx_r4", "RIDER", 50000.0 - 300.0) == 0  # exactly 300s before -> free
    rf.create_ride(conn, "fx_r5", "fx_u1", "fx_d1", 5000, 600, "fx_z", 1000.0, scheduled_at=50000.0)
    assert rf.cancel_ride(conn, "fx_r5", "RIDER", 50000.0 - 299.99) == 500
    rf.create_ride(conn, "fx_r6", "fx_u1", "fx_d1", 5000, 600, "fx_z", 1000.0, scheduled_at=50000.0)
    assert rf.cancel_ride(conn, "fx_r6", "DRIVER", 50000.0 - 10.0) == 0  # driver always free
    rf.create_ride(conn, "fx_r7", "fx_u1", "fx_d1", 5000, 600, "fx_z", 1000.0, scheduled_at=50000.0)
    assert rf.cancel_ride(conn, "fx_r7", "RIDER", 50000.0 + 1.0) == 500  # after scheduled time -> fee
    rf.create_ride(conn, "fx_r8", "fx_u1", "fx_d1", 5000, 600, "fx_z", 1000.0)
    assert rf.cancel_ride(conn, "fx_r8", "RIDER", 500.0) == 0  # negative elapsed -> free
    with pytest.raises(rf.RideStateError):
        rf.cancel_ride(conn, "fx_r1", "RIDER", 1400.0)
    with pytest.raises(rf.RideStateError):
        rf.cancel_ride(conn, "fx_r1", "DRIVER", 1400.0)
    with pytest.raises(rf.UnknownRide):
        rf.cancel_ride(conn, "fx_ghost", "RIDER", 1400.0)
    with pytest.raises(ValueError):
        rf.cancel_ride(conn, "fx_r2", "ALIEN", 1400.0)
    with pytest.raises(ValueError):
        rf.cancel_ride(conn, "fx_ghost", "ALIEN", 1400.0)  # by checked before ride lookup
    with pytest.raises(ValueError):
        rf.cancel_ride(conn, "fx_r2", "RIDER", float("nan"))
    with pytest.raises(ValueError):
        rf.cancel_ride(conn, "   ", "RIDER", 1400.0)
    old = _db(3)
    rf.create_ride(old, "fx_v3", "fx_u1", "fx_d1", 5000, 600, "fx_z", 1000.0)
    assert rf.cancel_ride(old, "fx_v3", "RIDER", 99999.0) == 0  # v<4 has no cancel fee
    assert old.execute("SELECT cancel_fee_cents, cancelled_by FROM rides WHERE ride_id = 'fx_v3'").fetchone() == (
        0, "RIDER")


def test_cancel_ride_does_not_consume_coupon_or_payout() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c_keep", "FIXED", 200, 0, 0, None)
    rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, coupon_code="fx_c_keep")
    assert rf.cancel_ride(conn, "fx_r1", "RIDER", NOON + 300.0) == 0
    assert conn.execute("SELECT used FROM coupons WHERE code = 'fx_c_keep'").fetchone()[0] == 0
    assert _count(conn, "driver_payouts") == 0
    # the coupon is still usable for a fresh ride
    assert rf.create_ride(conn, "fx_r2", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON,
                          coupon_code="fx_c_keep") == 1900
    assert rf.driver_earnings(conn, "fx_d1") == {"trips": 0, "gross_cents": 0, "share_cents": 0}


def test_cancel_ride_atomic_rollback() -> None:
    conn = _db(4)
    rf.create_ride(conn, "fx_r1", "fx_u1", "fx_d1", 5000, 600, "fx_z", 1000.0)
    conn.execute("CREATE TRIGGER fx_trg_cancel BEFORE UPDATE ON rides "
                 "BEGIN SELECT RAISE(ABORT, 'injected cancel failure'); END")
    conn.commit()
    before = _snapshot(conn)
    with pytest.raises(sqlite3.IntegrityError):
        rf.cancel_ride(conn, "fx_r1", "RIDER", 1300.0)
    assert _snapshot(conn) == before
    assert not conn.in_transaction
    conn.execute("DROP TRIGGER fx_trg_cancel")
    assert rf.cancel_ride(conn, "fx_r1", "RIDER", 1300.01) == 500


# -- earnings / compat_report ------------------------------------------------
def test_driver_earnings_breakdown_and_readonly() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c_earn", "FIXED", 100, 0, 0, None)
    rf.create_ride(conn, "fx_e1", "fx_u1", "fx_d1", 5000, 600, "fx_z", NOON, coupon_code="fx_c_earn")  # 2000
    rf.complete_ride(conn, "fx_e1", NOON + 10.0)
    rf.create_ride(conn, "fx_e2", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)  # 1500
    rf.complete_ride(conn, "fx_e2", NOON + 20.0)
    rf.create_ride(conn, "fx_e3", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)  # ongoing
    rf.create_ride(conn, "fx_e4", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)  # cancelled
    rf.cancel_ride(conn, "fx_e4", "DRIVER", NOON + 5.0)
    rf.create_ride(conn, "fx_e5", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, scheduled_at=NOON + 100.0)
    rf.create_ride(conn, "fx_e6", "fx_u2", "fx_d2", 5000, 600, "fx_z", NOON)  # other driver
    rf.complete_ride(conn, "fx_e6", NOON + 30.0)
    before = conn.total_changes
    earn = rf.driver_earnings(conn, "fx_d1")
    assert earn == {"trips": 2, "gross_cents": 3500, "share_cents": 2000 * 80 // 100 + 1500 * 80 // 100}
    assert rf.driver_earnings(conn, "fx_d2") == {"trips": 1, "gross_cents": 2100, "share_cents": 1680}
    assert conn.total_changes == before and not conn.in_transaction
    with pytest.raises(ValueError):
        rf.driver_earnings(conn, "  ")
    with pytest.raises(ValueError):
        rf.driver_earnings(conn, None)
    empty = sqlite3.connect(":memory:")
    assert rf.driver_earnings(empty, "fx_d1") == {"trips": 0, "gross_cents": 0, "share_cents": 0}


def test_compat_report_states_and_readonly() -> None:
    empty = sqlite3.connect(":memory:")
    assert rf.compat_report(empty) == {"schema_version": None, "rides_by_version": {},
                                       "rides_by_status": {}, "total_final_cents": 0}
    conn = _db(4)
    assert rf.compat_report(conn) == {"schema_version": 4, "rides_by_version": {},
                                      "rides_by_status": {}, "total_final_cents": 0}
    rf.create_ride(conn, "fx_v1", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON, version=1)
    rf.create_ride(conn, "fx_v2", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON, version=2)
    rf.create_ride(conn, "fx_v3", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON, version=3)
    rf.create_ride(conn, "fx_v4", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON, version=4)
    rf.complete_ride(conn, "fx_v4", NOON + 5.0)
    rf.create_ride(conn, "fx_v4s", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON,
                   scheduled_at=NOON + 60.0)
    rf.create_ride(conn, "fx_v4c", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON)
    rf.cancel_ride(conn, "fx_v4c", "RIDER", NOON + 1.0)
    before = conn.total_changes
    rep = rf.compat_report(conn)
    assert rep["schema_version"] == 4
    assert rep["rides_by_version"] == {"1": 1, "2": 1, "3": 1, "4": 3}
    assert rep["rides_by_status"] == {"ONGOING": 3, "COMPLETED": 1, "SCHEDULED": 1, "CANCELLED": 1}
    assert rep["total_final_cents"] == 1000 + 1300 + 1500 + 1500 * 3
    assert list(rep.keys()) == ["schema_version", "rides_by_version", "rides_by_status",
                                "total_final_cents"]
    assert conn.total_changes == before and not conn.in_transaction
    with pytest.raises(rf.UnknownVersion):
        rf.create_ride(conn, "fx_v5", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON, version=5)
    assert rf.create_ride(conn, "fx_v4s2", "fx_u1", "fx_d1", 1000, 600, "fx_z", NOON, version=4,
                          scheduled_at=NOON + 10.0) == 1500


# -- type matrix / exception priority / transactions -------------------------
def test_bool_nan_inf_and_text_guards_matrix() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c_tc", "FIXED", 100, 0, 0, None)
    rf.create_ride(conn, "fx_t_r1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)
    # bool is never an int
    for bad in (True, False, 1.5, "100", float("nan"), float("inf"), float("-inf"), None):
        with pytest.raises(rf.InvalidDistance):
            rf.quote(conn, bad, 0, "fx_z", NOON)
        with pytest.raises(rf.InvalidDuration):
            rf.quote(conn, 1000, bad, "fx_z", NOON)
    for bad_n in (float("nan"), float("inf"), float("-inf"), True, "12", None):
        with pytest.raises(ValueError):
            rf.quote(conn, 1000, 0, "fx_z", bad_n)
    for blank in ("", "   ", "\t\n", "\u3000", None, 7, b"fx_z"):
        with pytest.raises(ValueError):
            rf.quote(conn, 1000, 0, blank, NOON)
        with pytest.raises(ValueError):
            rf.set_surge(conn, blank, 12000, 1.0)
        with pytest.raises(ValueError):
            rf.create_coupon(conn, blank, "FIXED", 10, 0, 0, None)
        with pytest.raises(ValueError):
            rf.create_ride(conn, blank, "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)
        with pytest.raises(ValueError):
            rf.create_ride(conn, "fx_t_r2", blank, "fx_d1", 1000, 0, "fx_z", NOON)
        with pytest.raises(ValueError):
            rf.create_ride(conn, "fx_t_r2", "fx_u1", blank, 1000, 0, "fx_z", NOON)
        with pytest.raises(ValueError):
            rf.create_ride(conn, "fx_t_r2", "fx_u1", "fx_d1", 1000, 0, blank, NOON)
    # text is stored verbatim (no trim): " fx_t_r3 " != "fx_t_r3"
    assert rf.create_ride(conn, " fx_t_r3 ", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON) == 1500
    assert conn.execute("SELECT COUNT(*) FROM rides WHERE ride_id = 'fx_t_r3'").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM rides WHERE ride_id = ' fx_t_r3 '").fetchone()[0] == 1
    # create_ride version/now guards
    for bad_v in (True, 1.5, "4", 7, -1, 99):
        with pytest.raises(rf.UnknownVersion):
            rf.create_ride(conn, "fx_t_v", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, version=bad_v)
    with pytest.raises(ValueError):
        rf.create_ride(conn, "fx_t_n", "fx_u1", "fx_d1", 1000, 0, "fx_z", float("inf"))
    assert _count(conn, "rides") == 2  # nothing leaked from the failing calls


def test_exception_priority_matrix() -> None:
    conn = _db(4)
    with pytest.raises(rf.InvalidDistance):
        rf.quote(conn, 0, -1, "fx_z", float("nan"), version=9)  # distance first
    with pytest.raises(rf.InvalidDuration):
        rf.quote(conn, 1000, -1, "fx_z", float("nan"), version=9)  # duration before zone/at/version
    with pytest.raises(ValueError):
        rf.quote(conn, 1000, 0, "  ", float("nan"), version=9)  # zone before at/version
    with pytest.raises(ValueError):
        rf.quote(conn, 1000, 0, "fx_z", float("nan"), version=9)  # at before version
    with pytest.raises(rf.UnknownVersion):
        rf.quote(conn, 1000, 0, "fx_z", NOON, version=9, coupon_code="fx_c_any")  # version before coupon
    with pytest.raises(rf.FeatureUnavailable):
        rf.quote(conn, 1000, 0, "fx_z", NOON, version=2, coupon_code="fx_c_any")
    # complete_ride: unknown before state; TooEarly before update
    with pytest.raises(rf.UnknownRide):
        rf.complete_ride(conn, "fx_ghost", NOON)
    rf.create_ride(conn, "fx_p1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)
    rf.complete_ride(conn, "fx_p1", NOON + 1.0)
    with pytest.raises(rf.RideStateError):
        rf.complete_ride(conn, "fx_p1", NOON + 2.0)
    with pytest.raises(rf.RideStateError):
        rf.cancel_ride(conn, "fx_p1", "RIDER", NOON + 2.0)
    # cancel_ride: by first, then unknown, then state
    with pytest.raises(ValueError):
        rf.cancel_ride(conn, "fx_p1", "ALIEN", NOON + 2.0)
    with pytest.raises(ValueError):
        rf.cancel_ride(conn, "fx_ghost", "ALIEN", float("nan"))


def test_failed_calls_leave_tables_byte_identical() -> None:
    conn = _db(4)
    rf.create_coupon(conn, "fx_c_snap", "FIXED", 100, 5000, 0, None)
    rf.create_ride(conn, "fx_s1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, scheduled_at=NOON + 1000.0)
    before = _snapshot(conn)
    failures: list[tuple[Any, tuple[Any, ...], type[Exception]]] = [
        (rf.create_ride, ("fx_s2", "fx_u1", "fx_d1", 0, 0, "fx_z", NOON), rf.InvalidDistance),
        (rf.create_ride, ("fx_s2", "fx_u1", "fx_d1", 1000, -1, "fx_z", NOON), rf.InvalidDuration),
        (rf.create_ride, ("fx_s1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON), rf.DuplicateRide),
        (rf.create_ride, ("fx_s2", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, None, "fx_c_snap"),
         rf.CouponMinSpend),
        (rf.create_ride, ("fx_s2", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, None, "fx_c_none"),
         rf.UnknownCoupon),
        (rf.create_ride, ("fx_s2", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON, None, None, NOON),
         rf.InvalidSchedule),
        (rf.complete_ride, ("fx_s1", NOON + 999.0), rf.TooEarly),
        (rf.complete_ride, ("fx_nope", NOON), rf.UnknownRide),
        (rf.cancel_ride, ("fx_s1", "ALIEN", NOON), ValueError),
        (rf.cancel_ride, ("fx_nope", "RIDER", NOON), rf.UnknownRide),
        (rf.set_surge, ("fx_z", 99999, 1.0), rf.InvalidSurge),
        (rf.create_coupon, ("fx_c_snap", "FIXED", 100, 0, 0, None), rf.DuplicateCoupon),
        (rf.migrate, (3, 1.0), rf.MigrationRegression),
        (rf.create_coupon, ("fx_c_bad", "PCT", 101, 0, 0, None), rf.InvalidCoupon),
    ]
    for fn, args, exc in failures:
        with pytest.raises(exc):
            fn(conn, *args)
        assert _snapshot(conn) == before, (fn.__name__, args)
        assert not conn.in_transaction, fn.__name__


def test_caller_transaction_preserved_on_failure_and_committed_on_success() -> None:
    conn = _db(4)
    rf.create_ride(conn, "fx_tx_r", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)
    conn.execute("CREATE TRIGGER fx_trg_upd BEFORE UPDATE ON rides "
                 "BEGIN SELECT RAISE(ABORT, 'injected update failure'); END")
    conn.commit()
    conn.execute("INSERT INTO zones (zone, surge_bp, updated_at) VALUES ('fx_tx_zone', 12000, 1.0)")
    assert conn.in_transaction
    with pytest.raises(sqlite3.IntegrityError):
        rf.cancel_ride(conn, "fx_tx_r", "RIDER", NOON + 10.0)
    assert conn.in_transaction  # caller's earlier uncommitted write survives the savepoint rollback
    assert conn.execute("SELECT surge_bp FROM zones WHERE zone = 'fx_tx_zone'").fetchone()[0] == 12000
    assert conn.execute("SELECT status FROM rides WHERE ride_id = 'fx_tx_r'").fetchone()[0] == "ONGOING"
    conn.rollback()
    assert not conn.in_transaction
    assert conn.execute("SELECT COUNT(*) FROM zones WHERE zone = 'fx_tx_zone'").fetchone()[0] == 0
    conn.execute("DROP TRIGGER fx_trg_upd")
    conn.commit()
    # success path commits caller's pending write together with the function's own write
    conn.execute("INSERT INTO zones (zone, surge_bp, updated_at) VALUES ('fx_tx_zone2', 11000, 1.0)")
    rf.set_surge(conn, "fx_tx_zone2", 13000, 5.0)
    assert not conn.in_transaction
    assert conn.execute("SELECT surge_bp, updated_at FROM zones WHERE zone = 'fx_tx_zone2'").fetchone() == (
        13000, 5.0)


def test_row_factory_connection_full_lifecycle() -> None:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    rf.init_db(conn)
    rf.migrate(conn, 4, 0.0)
    rf.set_surge(conn, "fx_z_rf", 11000, 1.0)
    rf.create_coupon(conn, "fx_c_rf", "PCT", 10, 0, 0, None)
    final = rf.create_ride(conn, "fx_rf1", "fx_u1", "fx_d1", 5000, 600, "fx_z_rf", NOON,
                           coupon_code="fx_c_rf")
    assert final == 2079  # pre 2310, 10% = 231, final 2079
    assert rf.complete_ride(conn, "fx_rf1", NOON + 10.0) == final
    assert rf.driver_earnings(conn, "fx_d1")["trips"] == 1
    assert rf.schema_version(conn) == 4
    assert rf.compat_report(conn)["rides_by_status"] == {"COMPLETED": 1}


def test_multi_connection_file_db_visibility(tmp_path: Path) -> None:
    db = tmp_path / "fx_ride.db"
    conn1 = sqlite3.connect(db)
    rf.init_db(conn1)
    rf.migrate(conn1, 4, 0.0)
    conn2 = sqlite3.connect(db)
    assert rf.schema_version(conn2) == 4
    rf.create_ride(conn1, "fx_mc1", "fx_u1", "fx_d1", 1000, 0, "fx_z", NOON)
    assert conn2.execute("SELECT COUNT(*) FROM rides").fetchone()[0] == 1
    rf.complete_ride(conn1, "fx_mc1", NOON + 5.0)
    assert conn2.execute("SELECT status FROM rides WHERE ride_id = 'fx_mc1'").fetchone()[0] == "COMPLETED"
    assert rf.compat_report(conn2)["rides_by_status"] == {"COMPLETED": 1}
    conn1.close()
    conn2.close()


def test_end_to_end_evolution_across_versions_never_rewrites_old_rides() -> None:
    conn = sqlite3.connect(":memory:")
    rf.init_db(conn)
    rf.migrate(conn, 1, 0.0)
    assert rf.create_ride(conn, "fx_e_v1", "fx_u1", "fx_d1", 1500, 600, "fx_z", NOON) == 1100
    rf.migrate(conn, 2, 1.0)
    assert rf.create_ride(conn, "fx_e_v2", "fx_u1", "fx_d1", 1000, 61, "fx_z", NOON) == 1060
    rf.migrate(conn, 3, 2.0)
    rf.set_surge(conn, "fx_e_z", 12000, 2.5)
    rf.create_coupon(conn, "fx_e_c", "PCT", 10, 0, 0, None)
    assert rf.create_ride(conn, "fx_e_v3", "fx_u1", "fx_d1", 5000, 600, "fx_e_z", NOON,
                          coupon_code="fx_e_c") == 2268  # pre 2520 -> 10% 252 -> 2268
    rf.migrate(conn, 4, 3.0)
    assert rf.create_ride(conn, "fx_e_v4", "fx_u1", "fx_d1", 5000, 600, "fx_e_z", NOON,
                          scheduled_at=NIGHT23) == 2940
    # old rows keep the prices computed under their own version
    assert conn.execute("SELECT final_cents, pricing_version FROM rides WHERE ride_id = 'fx_e_v1'").fetchone() == (
        1100, 1)
    assert conn.execute("SELECT final_cents FROM rides WHERE ride_id = 'fx_e_v2'").fetchone()[0] == 1060
    assert conn.execute("SELECT final_cents FROM rides WHERE ride_id = 'fx_e_v3'").fetchone()[0] == 2268
    assert conn.execute("SELECT final_cents, status FROM rides WHERE ride_id = 'fx_e_v4'").fetchone() == (
        2940, "SCHEDULED")
    # the coupon used by fx_e_v3 is consumed only once fx_e_v3 completes
    assert conn.execute("SELECT used FROM coupons WHERE code = 'fx_e_c'").fetchone()[0] == 0
    rf.complete_ride(conn, "fx_e_v3", NOON + 100.0)
    assert conn.execute("SELECT used FROM coupons WHERE code = 'fx_e_c'").fetchone()[0] == 1
    # v3 ride completion writes no payout; the scheduled v4 ride does
    assert rf.complete_ride(conn, "fx_e_v4", NIGHT23) == 2940
    payouts = conn.execute("SELECT ride_id, amount_cents FROM driver_payouts ORDER BY ride_id").fetchall()
    assert payouts == [("fx_e_v4", 2940 * 80 // 100)]
    rep = rf.compat_report(conn)
    assert rep["schema_version"] == 4
    assert rep["rides_by_version"] == {"1": 1, "2": 1, "3": 1, "4": 1}
    assert rep["total_final_cents"] == 1100 + 1060 + 2268 + 2940
