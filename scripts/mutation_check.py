#!/usr/bin/env python3
"""Mutation testing for Harbor task #17145.

Each mutant is a single semantic change applied to the reference module
(app/ride_fare_evolution.py) inside a throw-away copy of the workdir. A mutant is
killed when the grading suite (tests/test_outputs.py) fails on the mutated copy.
The full report is written to docs/mutation_report.json.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TASK_ROOT = Path(__file__).resolve().parents[1]
MODULE = "app/ride_fare_evolution.py"
TASK_ID = "17145"

Mutant = tuple[str, str, str, str]  # label, description, old, new

MUTANTS: list[Mutant] = [
    # -- constants ----------------------------------------------------------
    ("base_fare_900", "BASE_FARE_CENTS 800 -> 900", "BASE_FARE_CENTS = 800", "BASE_FARE_CENTS = 900"),
    ("per_km_250", "PER_KM_CENTS 200 -> 250", "PER_KM_CENTS = 200", "PER_KM_CENTS = 250"),
    ("per_min_60", "PER_MIN_CENTS 30 -> 60", "PER_MIN_CENTS = 30", "PER_MIN_CENTS = 60"),
    ("night_bp_2500", "NIGHT_SURCHARGE_BP 2000 -> 2500", "NIGHT_SURCHARGE_BP = 2000", "NIGHT_SURCHARGE_BP = 2500"),
    ("night_start_22", "NIGHT_START_HOUR 23 -> 22", "NIGHT_START_HOUR = 23", "NIGHT_START_HOUR = 22"),
    ("night_end_6", "NIGHT_END_HOUR 5 -> 6", "NIGHT_END_HOUR = 5", "NIGHT_END_HOUR = 6"),
    ("min_fare_1400", "MIN_FARE_CENTS 1500 -> 1400", "MIN_FARE_CENTS = 1500", "MIN_FARE_CENTS = 1400"),
    ("surge_cap_15000", "SURGE_CAP_BP 20000 -> 15000", "SURGE_CAP_BP = 20000", "SURGE_CAP_BP = 15000"),
    ("cancel_window_600", "CANCEL_FREE_WINDOW_SEC 300.0 -> 600.0",
     "CANCEL_FREE_WINDOW_SEC = 300.0", "CANCEL_FREE_WINDOW_SEC = 600.0"),
    ("cancel_fee_400", "CANCEL_FEE_CENTS 500 -> 400", "CANCEL_FEE_CENTS = 500", "CANCEL_FEE_CENTS = 400"),
    ("driver_share_70", "DRIVER_SHARE_PCT 80 -> 70", "DRIVER_SHARE_PCT = 80", "DRIVER_SHARE_PCT = 70"),
    ("max_distance_1m", "MAX_DISTANCE_M 2_000_000 -> 1_000_000",
     "MAX_DISTANCE_M = 2_000_000", "MAX_DISTANCE_M = 1_000_000"),
    # -- guards -------------------------------------------------------------
    ("bool_as_int", "_is_int accepts bool as int",
     "return isinstance(value, int) and not isinstance(value, bool)", "return isinstance(value, int)"),
    ("is_number_accepts_bool", "_is_number accepts bool",
     "if isinstance(value, bool) or not isinstance(value, (int, float)):",
     "if not isinstance(value, (int, float)):"),
    ("isfinite_removed", "_is_number no longer rejects NaN/Inf",
     "return math.isfinite(float(value))", "return True"),
    ("text_no_strip", "_require_text accepts whitespace-only strings",
     "if not isinstance(value, str) or not value.strip():",
     "if not isinstance(value, str) or not value:"),
    ("text_trimmed", "_require_text trims stored text", "    return value\n\n\ndef _require_now",
     "    return value.strip()\n\n\ndef _require_now"),
    # -- migration / schema_version ----------------------------------------
    ("schema_version_min", "schema_version uses MIN(version)",
     "SELECT MAX(version) FROM schema_migrations", "SELECT MIN(version) FROM schema_migrations"),
    ("schema_version_zero", "schema_version returns 0 instead of None on empty table",
     "return int(ver) if ver is not None else None", "return int(ver or 0)"),
    ("migrate_target_123", "migrate rejects target 4",
     "if not _is_int(target) or target not in VALID_VERSIONS:",
     "if not _is_int(target) or target not in (1, 2, 3):"),
    ("migrate_regression_inclusive", "target == current raises MigrationRegression",
     "if current is not None and target < current:", "if current is not None and target <= current:"),
    ("migrate_reapplies", "migrate ignores the applied set and re-inserts versions",
     "if version in applied:", "if False:"),
    ("migrate_applied_at_shifted", "migrate writes applied_at = now + 1",
     "VALUES (?, ?)\", (version, ts)", "VALUES (?, ?)\", (version, ts + 1.0)"),
    # -- set_surge / create_coupon -----------------------------------------
    ("surge_requires_schema4", "set_surge requires schema >= 4",
     "    if (schema_version(conn) or 0) < 3:\n        raise FeatureUnavailable(\"set_surge requires schema >= 3\")",
     "    if (schema_version(conn) or 0) < 4:\n        raise FeatureUnavailable(\"set_surge requires schema >= 4\")"),
    ("surge_lower_inclusive", "bp == 10000 rejected",
     "bp < SURGE_BASE_BP or bp > SURGE_CAP_BP", "bp <= SURGE_BASE_BP or bp > SURGE_CAP_BP"),
    ("surge_upper_exclusive", "bp == 20000 rejected",
     "bp < SURGE_BASE_BP or bp > SURGE_CAP_BP", "bp < SURGE_BASE_BP or bp >= SURGE_CAP_BP"),
    ("surge_updated_at_zero", "set_surge stores updated_at = 0.0",
     "(zone, bp, ts),", "(zone, bp, 0.0),"),
    ("coupon_pct_limit_101", "PCT value 101 accepted",
     "if kind == \"PCT\" and value > 100:", "if kind == \"PCT\" and value > 101:"),
    ("coupon_min_fare_negative", "negative min_fare_cents accepted",
     "if not _is_int(min_fare_cents) or min_fare_cents < 0:",
     "if not _is_int(min_fare_cents) or min_fare_cents < -1:"),
    ("coupon_max_disc_negative", "negative max_discount_cents accepted",
     "if not _is_int(max_discount_cents) or max_discount_cents < 0:",
     "if not _is_int(max_discount_cents) or max_discount_cents < -1:"),
    # -- quote: validation & version gates ---------------------------------
    ("distance_zero_allowed", "distance_m == 0 accepted",
     "distance_m <= 0 or distance_m > MAX_DISTANCE_M", "distance_m < 0 or distance_m > MAX_DISTANCE_M"),
    ("distance_max_exclusive", "distance_m == 2000000 rejected",
     "distance_m <= 0 or distance_m > MAX_DISTANCE_M", "distance_m <= 0 or distance_m >= MAX_DISTANCE_M"),
    ("duration_negative_one", "duration_sec == -1 accepted",
     "if not _is_int(duration_sec) or duration_sec < 0:",
     "if not _is_int(duration_sec) or duration_sec < -1:"),
    ("quote_v3_schema_gate_off", "quote version 3 allowed on schema 2",
     "if ver >= 3 and (current is None or current < 3):",
     "if ver >= 4 and (current is None or current < 3):"),
    ("coupon_below_v3_allowed", "coupon accepted on pricing version 2",
     "        if ver < 3:\n            raise FeatureUnavailable(\"coupons require pricing version >= 3\")",
     "        if ver < 2:\n            raise FeatureUnavailable(\"coupons require pricing version >= 2\")"),
    # -- quote: formulas ----------------------------------------------------
    ("distance_round_floor", "distance_cents floors instead of ceil",
     "distance_cents = (distance_m * PER_KM_CENTS + 999) // 1000",
     "distance_cents = (distance_m * PER_KM_CENTS) // 1000"),
    ("v1_final_drops_distance", "v1 final_cents ignores distance",
     "\"final_cents\": base_cents + distance_cents,", "\"final_cents\": base_cents,"),
    ("time_round_floor", "time_cents floors minutes instead of ceil",
     "time_cents = ((duration_sec + 59) // 60) * PER_MIN_CENTS",
     "time_cents = (duration_sec // 60) * PER_MIN_CENTS"),
    ("hour_mod_43200", "hour computed modulo half a day",
     "hour = int((at_ts % 86400) // 3600)", "hour = int((at_ts % 43200) // 3600)"),
    ("night_start_strict", "night starts strictly after 23:00",
     "is_night = hour >= NIGHT_START_HOUR or hour < NIGHT_END_HOUR",
     "is_night = hour > NIGHT_START_HOUR or hour < NIGHT_END_HOUR"),
    ("night_end_inclusive", "night includes 05:00",
     "is_night = hour >= NIGHT_START_HOUR or hour < NIGHT_END_HOUR",
     "is_night = hour >= NIGHT_START_HOUR or hour <= NIGHT_END_HOUR"),
    ("night_drops_early_morning", "night ignores hours before 05:00",
     "is_night = hour >= NIGHT_START_HOUR or hour < NIGHT_END_HOUR",
     "is_night = hour >= NIGHT_START_HOUR"),
    ("night_round_down", "night surcharge floors instead of rounding half up",
     "night_cents = (subtotal * NIGHT_SURCHARGE_BP + 5000) // 10000 if is_night else 0",
     "night_cents = (subtotal * NIGHT_SURCHARGE_BP) // 10000 if is_night else 0"),
    ("v2_final_drops_night", "v2 final_cents ignores night surcharge",
     "\"final_cents\": subtotal + night_cents,", "\"final_cents\": subtotal,"),
    ("surge_default_cap", "unregistered zone defaults to 20000 bp",
     "surge_bp = int(row[0]) if row is not None else SURGE_BASE_BP",
     "surge_bp = int(row[0]) if row is not None else SURGE_CAP_BP"),
    ("surge_no_scale", "surge multiplies subtotal by bp directly",
     "surge_cents = (subtotal * (surge_bp - SURGE_BASE_BP) + 5000) // 10000",
     "surge_cents = (subtotal * surge_bp + 5000) // 10000"),
    ("surge_round_down", "surge floors instead of rounding half up",
     "surge_cents = (subtotal * (surge_bp - SURGE_BASE_BP) + 5000) // 10000",
     "surge_cents = (subtotal * (surge_bp - SURGE_BASE_BP)) // 10000"),
    ("pre_drops_night", "v3 pre ignores night surcharge",
     "pre = subtotal + night_cents + surge_cents", "pre = subtotal + surge_cents"),
    # -- coupons ------------------------------------------------------------
    ("coupon_expiry_inclusive", "expires_at == at treated as expired",
     "if expires_at is not None and float(expires_at) < at_ts:",
     "if expires_at is not None and float(expires_at) <= at_ts:"),
    ("coupon_min_spend_inclusive", "pre == min_fare rejected",
     "if pre < int(min_fare):", "if pre <= int(min_fare):"),
    ("coupon_used_before_min_spend", "CouponUsed beats CouponMinSpend",
     "if pre < int(min_fare):", "if pre < int(min_fare) and int(used) == 0:"),
    ("coupon_used_ignored", "used coupon accepted",
     "if int(used) == 1:", "if int(used) == 2:"),
    ("coupon_pct_round_down", "PCT discount floors instead of rounding half up",
     "raw = int(value) if kind == \"FIXED\" else (pre * int(value) + 50) // 100",
     "raw = int(value) if kind == \"FIXED\" else (pre * int(value)) // 100"),
    ("coupon_kind_swapped", "FIXED and PCT branches swapped",
     "raw = int(value) if kind == \"FIXED\" else (pre * int(value) + 50) // 100",
     "raw = int(value) if kind == \"PCT\" else (pre * int(value) + 50) // 100"),
    ("coupon_zero_cap_is_cap", "max_discount_cents == 0 treated as a zero cap",
     "if int(max_disc) > 0:", "if int(max_disc) >= 0:"),
    ("coupon_cap_ignored", "max_discount_cents cap not applied",
     "raw = min(raw, int(max_disc))", "raw = raw"),
    ("min_fare_floor_dropped", "minimum fare floor dropped",
     "final_cents = max(pre - discount, MIN_FARE_CENTS)", "final_cents = pre - discount"),
    ("min_fare_ignores_discount", "final ignores discount above the floor",
     "final_cents = max(pre - discount, MIN_FARE_CENTS)", "final_cents = max(pre, MIN_FARE_CENTS)"),
    ("discount_clamp_removed", "discount_cents may go negative under the floor",
     "discount_cents = max(0, pre - final_cents)", "discount_cents = pre - final_cents"),
    # -- create_ride --------------------------------------------------------
    ("create_ride_schema_none_allowed", "create_ride skips the schema-not-migrated guard",
     "    if current is None:\n        raise UnknownVersion(\"schema not migrated\")",
     "    if False:\n        raise UnknownVersion(\"schema not migrated\")"),
    ("create_ride_version_gt_schema", "version > schema accepted up to +1",
     "if ver > current:", "if ver > current + 1:"),
    ("schedule_v3_allowed", "scheduling allowed from pricing version 3",
     "        if ver < 4:\n            raise FeatureUnavailable(\"scheduling requires pricing version >= 4\")",
     "        if ver < 3:\n            raise FeatureUnavailable(\"scheduling requires pricing version >= 3\")"),
    ("schedule_lt_not_le", "scheduled_at == now accepted",
     "if scheduled_ts <= now_ts:", "if scheduled_ts < now_ts:"),
    ("schedule_price_uses_now", "scheduled ride priced at now instead of scheduled_at",
     "at_ts = scheduled_ts if scheduled_ts is not None else now_ts", "at_ts = now_ts"),
    ("create_ride_status_ongoing", "scheduled ride stored as ONGOING",
     "status = \"SCHEDULED\" if scheduled_ts is not None else \"ONGOING\"", "status = \"ONGOING\""),
    ("create_ride_created_at_scheduled", "created_at stores scheduled_at",
     "ride_id, rider_id, driver_id, zone, distance_m, duration_sec, scheduled_ts, now_ts,",
     "ride_id, rider_id, driver_id, zone, distance_m, duration_sec, scheduled_ts, scheduled_ts,"),
    # -- complete_ride ------------------------------------------------------
    ("complete_too_early_inclusive", "complete at scheduled_at rejected as TooEarly",
     "now_ts < float(scheduled_at):", "now_ts <= float(scheduled_at):"),
    ("complete_completed_allowed", "COMPLETED ride may be completed again",
     "if status not in (\"ONGOING\", \"SCHEDULED\"):\n        raise RideStateError(f\"ride {ride_id} is {status}\")\n    if status == \"SCHEDULED\"",
     "if status not in (\"ONGOING\", \"SCHEDULED\", \"COMPLETED\"):\n        raise RideStateError(f\"ride {ride_id} is {status}\")\n    if status == \"SCHEDULED\""),
    ("complete_coupon_not_used", "complete_ride does not mark the coupon used",
     "\"UPDATE coupons SET used = 1 WHERE code = ?\"", "\"UPDATE coupons SET used = 0 WHERE code = ?\""),
    ("payout_for_v3", "v3 rides also write driver_payouts",
     "if int(pricing_version) >= 4:\n            conn.execute(\n                \"INSERT OR IGNORE INTO driver_payouts",
     "if int(pricing_version) >= 3:\n            conn.execute(\n                \"INSERT OR IGNORE INTO driver_payouts"),
    ("payout_replace", "payout uses INSERT OR REPLACE (overwrites existing row)",
     "\"INSERT OR IGNORE INTO driver_payouts", "\"INSERT OR REPLACE INTO driver_payouts"),
    ("payout_round_ceil", "driver share rounded up instead of floored",
     "final * DRIVER_SHARE_PCT // 100, now_ts", "(final * DRIVER_SHARE_PCT + 99) // 100, now_ts"),
    # -- cancel_ride --------------------------------------------------------
    ("cancel_by_unchecked", "cancel_ride skips the canceller validation",
     "if by not in VALID_CANCELLERS:", "if False:"),
    ("cancel_driver_charged", "DRIVER cancellation is charged",
     "if int(pricing_version) >= 4 and by == \"RIDER\":", "if int(pricing_version) >= 4:"),
    ("cancel_v3_charged", "v3 cancellation is charged",
     "if int(pricing_version) >= 4 and by == \"RIDER\":", "if int(pricing_version) >= 3 and by == \"RIDER\":"),
    ("scheduled_cancel_window_inclusive", "300s before scheduled treated as chargeable",
     "if scheduled_at is None or float(scheduled_at) - now_ts < CANCEL_FREE_WINDOW_SEC:",
     "if scheduled_at is None or float(scheduled_at) - now_ts <= CANCEL_FREE_WINDOW_SEC:"),
    ("ongoing_cancel_window_inclusive", "300s elapsed treated as chargeable",
     "elif now_ts - float(created_at) > CANCEL_FREE_WINDOW_SEC:",
     "elif now_ts - float(created_at) >= CANCEL_FREE_WINDOW_SEC:"),
    ("cancel_fee_not_stored", "cancel_fee_cents stored as 0",
     "(now_ts, fee, by, ride_id),", "(now_ts, 0, by, ride_id),"),
    ("cancel_by_hardcoded", "cancelled_by always stored as RIDER",
     "(now_ts, fee, by, ride_id),", "(now_ts, fee, \"RIDER\", ride_id),"),
    # -- earnings / compat_report ------------------------------------------
    ("earnings_counts_all_statuses", "driver_earnings counts every ride status",
     "\"WHERE driver_id = ? AND status = 'COMPLETED'\",", "\"WHERE driver_id = ?\","),
    ("earnings_v3_queries_payouts", "driver_earnings reads driver_payouts before schema 4",
     "    if current >= 4:\n        share_row = conn.execute(",
     "    if current >= 1:\n        share_row = conn.execute("),
    ("earnings_share_zero", "driver_earnings share_cents always 0",
     "share = int(share_row[0])", "share = 0"),
    ("earnings_schema_none_share", "driver_earnings on empty schema returns share 1",
     "return {\"trips\": 0, \"gross_cents\": 0, \"share_cents\": 0}",
     "return {\"trips\": 0, \"gross_cents\": 0, \"share_cents\": 1}"),
    ("compat_version_keys_int", "compat_report uses int keys for rides_by_version",
     "str(v): int(c)", "v: int(c)"),
    ("compat_total_completed_only", "compat_report sums only COMPLETED rides",
     "SELECT COALESCE(SUM(final_cents), 0) FROM rides",
     "SELECT COALESCE(SUM(final_cents), 0) FROM rides WHERE status = 'COMPLETED'"),
    ("compat_none_total", "compat_report on empty schema reports total -1",
     "            \"rides_by_status\": {},\n            \"total_final_cents\": 0,",
     "            \"rides_by_status\": {},\n            \"total_final_cents\": -1,"),
]


def _failed_tests(output: str) -> list[str]:
    names: list[str] = []
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith("FAILED "):
            name = stripped.split()[1]
            names.append(name)
    return names


def main() -> int:
    workdir = Path(sys.argv[1]).resolve()
    source = (workdir / MODULE).read_text(encoding="utf-8")
    results: list[dict[str, object]] = []
    invalid: list[str] = []
    killed = 0
    for label, description, old, new in MUTANTS:
        occurrences = source.count(old)
        if occurrences != 1:
            invalid.append(label)
            results.append({
                "label": label, "description": description, "module": MODULE,
                "status": "invalid", "reason": f"pattern occurrences = {occurrences}",
                "failed_tests": [],
            })
            continue
        with tempfile.TemporaryDirectory(prefix=".mut-", dir=str(workdir.parent)) as tmp:
            copy = Path(tmp) / "work"
            shutil.copytree(
                workdir, copy,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", ".mypy_cache",
                                              ".ruff_cache", ".trial-*"),
            )
            (copy / MODULE).write_text(source.replace(old, new, 1), encoding="utf-8")
            env = dict(os.environ)
            env["HARBOR_WORKDIR"] = str(copy)
            env["HARBOR_MUTATION_RUN"] = "1"
            proc = subprocess.run(
                [sys.executable, "-m", "pytest", "tests/test_outputs.py", "-q", "-x",
                 "--tb=no", "-p", "no:cacheprovider"],
                cwd=TASK_ROOT, env=env, capture_output=True, text=True, timeout=180,
            )
            failed = _failed_tests(proc.stdout + "\n" + proc.stderr)
            is_killed = proc.returncode != 0
            if is_killed and not failed:
                failed = ["<pytest error>"]
            if is_killed:
                killed += 1
            results.append({
                "label": label, "description": description, "module": MODULE,
                "status": "killed" if is_killed else "survived",
                "returncode": proc.returncode, "failed_tests": failed,
            })
    total = len(MUTANTS)
    report = {
        "task_id": TASK_ID,
        "python": sys.version.split()[0],
        "mutants": total,
        "killed": killed,
        "kill_rate": round(killed / total, 3) if total else 0.0,
        "invalid": invalid,
        "results": results,
    }
    out = TASK_ROOT / "docs" / "mutation_report.json"
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    summary = {
        "mutants": total, "killed": killed, "kill_rate": report["kill_rate"],
        "invalid": invalid,
        "survived": [r["label"] for r in results if r["status"] == "survived"],
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if (killed == total and not invalid) else 1


if __name__ == "__main__":
    sys.exit(main())
