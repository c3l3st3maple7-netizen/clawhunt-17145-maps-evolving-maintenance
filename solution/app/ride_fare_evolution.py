"""Reference solution for Harbor task #17145 (地图与出行 · 多轮需求演进的持续维护).

Ride fare evolution schema v1..v4:
  v1 distance-only fare
  v2 per-minute time fare + night surcharge (23:00-05:00 UTC)
  v3 surge pricing (zones) + fixed/percent coupons + minimum fare
  v4 scheduled rides (price locked at scheduled_at) + cancel fee window + driver payout (80%)

Every public function validates its inputs before touching the database (rejecting ``bool``,
non-finite numbers and blank/non-str identifiers) and keeps multi-statement writes atomic
through SQLite SAVEPOINTs (ROLLBACK TO SAVEPOINT on failure, RELEASE + COMMIT on success).
"""
from __future__ import annotations

import math
import sqlite3
from typing import Any, TypeGuard

BASE_FARE_CENTS = 800
PER_KM_CENTS = 200
PER_MIN_CENTS = 30
NIGHT_SURCHARGE_BP = 2000
NIGHT_START_HOUR = 23
NIGHT_END_HOUR = 5
MIN_FARE_CENTS = 1500
SURGE_BASE_BP = 10000
SURGE_CAP_BP = 20000
CANCEL_FREE_WINDOW_SEC = 300.0
CANCEL_FEE_CENTS = 500
DRIVER_SHARE_PCT = 80
MAX_DISTANCE_M = 2_000_000
VALID_VERSIONS = (1, 2, 3, 4)
VALID_STATUSES = ("ONGOING", "SCHEDULED", "COMPLETED", "CANCELLED")
VALID_CANCELLERS = ("RIDER", "DRIVER")
VALID_COUPON_KINDS = ("FIXED", "PCT")


class UnknownVersion(Exception):
    pass


class MigrationRegression(Exception):
    pass


class FeatureUnavailable(Exception):
    pass


class InvalidDistance(Exception):
    pass


class InvalidDuration(Exception):
    pass


class InvalidSurge(Exception):
    pass


class InvalidCoupon(Exception):
    pass


class DuplicateCoupon(Exception):
    pass


class UnknownCoupon(Exception):
    pass


class CouponExpired(Exception):
    pass


class CouponMinSpend(Exception):
    pass


class CouponUsed(Exception):
    pass


class DuplicateRide(Exception):
    pass


class UnknownRide(Exception):
    pass


class InvalidSchedule(Exception):
    pass


class RideStateError(Exception):
    pass


class TooEarly(Exception):
    pass


V1_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS schema_migrations (
        version INTEGER PRIMARY KEY CHECK(version BETWEEN 1 AND 4),
        applied_at REAL NOT NULL
    )
    """,
    """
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
    )
    """,
)
V2_STATEMENTS = (
    "CREATE INDEX IF NOT EXISTS idx_rides_rider ON rides (rider_id)",
    "CREATE INDEX IF NOT EXISTS idx_rides_driver ON rides (driver_id, status)",
)
V3_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS zones (
        zone TEXT PRIMARY KEY CHECK(length(trim(zone)) > 0),
        surge_bp INTEGER NOT NULL DEFAULT 10000 CHECK(surge_bp >= 10000 AND surge_bp <= 20000),
        updated_at REAL NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS coupons (
        code TEXT PRIMARY KEY CHECK(length(trim(code)) > 0),
        kind TEXT NOT NULL CHECK(kind IN ('FIXED', 'PCT')),
        value INTEGER NOT NULL CHECK(value > 0),
        min_fare_cents INTEGER NOT NULL CHECK(min_fare_cents >= 0),
        max_discount_cents INTEGER NOT NULL CHECK(max_discount_cents >= 0),
        expires_at REAL,
        used INTEGER NOT NULL DEFAULT 0 CHECK(used IN (0, 1)),
        CHECK(kind <> 'PCT' OR (value >= 1 AND value <= 100))
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_coupons_used ON coupons (used)",
)
V4_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS driver_payouts (
        payout_id INTEGER PRIMARY KEY AUTOINCREMENT,
        driver_id TEXT NOT NULL CHECK(length(trim(driver_id)) > 0),
        ride_id TEXT NOT NULL UNIQUE CHECK(length(trim(ride_id)) > 0),
        amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
        at REAL NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_payouts_driver ON driver_payouts (driver_id)",
)
MIGRATION_STATEMENTS: dict[int, tuple[str, ...]] = {
    1: V1_STATEMENTS,
    2: V2_STATEMENTS,
    3: V3_STATEMENTS,
    4: V4_STATEMENTS,
}


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: object) -> TypeGuard[int | float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(float(value))


def _require_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be a non-empty string")
    return value


def _require_now(value: object, label: str = "now") -> float:
    if not _is_number(value):
        raise ValueError(f"{label} must be a finite number: {value!r}")
    return float(value)


def init_db(conn: sqlite3.Connection) -> None:
    """Ensure the schema_migrations control table exists (idempotent, version still None)."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations ("
        "version INTEGER PRIMARY KEY CHECK(version BETWEEN 1 AND 4), applied_at REAL NOT NULL)"
    )
    conn.commit()


def schema_version(conn: sqlite3.Connection) -> int | None:
    row = conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'schema_migrations'"
    ).fetchone()
    if row is None:
        return None
    ver = conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
    return int(ver) if ver is not None else None


def migrate(conn: sqlite3.Connection, target: int, now: float) -> int:
    if not _is_int(target) or target not in VALID_VERSIONS:
        raise UnknownVersion(str(target))
    ts = _require_now(now)
    current = schema_version(conn)
    if current is not None and target < current:
        raise MigrationRegression(f"{target} < {current}")
    applied: set[int] = set()
    if current is not None:
        applied = {int(r[0]) for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}
    conn.execute("SAVEPOINT sp_migrate")
    try:
        for version in range(1, target + 1):
            if version in applied:
                continue
            for statement in MIGRATION_STATEMENTS[version]:
                conn.execute(statement)
            conn.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)", (version, ts)
            )
        conn.execute("RELEASE SAVEPOINT sp_migrate")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_migrate")
        conn.execute("RELEASE SAVEPOINT sp_migrate")
        raise
    conn.commit()
    return target


def set_surge(conn: sqlite3.Connection, zone: str, bp: int, now: float) -> None:
    if (schema_version(conn) or 0) < 3:
        raise FeatureUnavailable("set_surge requires schema >= 3")
    zone = _require_text(zone, "zone")
    if not _is_int(bp) or bp < SURGE_BASE_BP or bp > SURGE_CAP_BP:
        raise InvalidSurge(str(bp))
    ts = _require_now(now)
    conn.execute("SAVEPOINT sp_set_surge")
    try:
        conn.execute(
            "INSERT INTO zones (zone, surge_bp, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(zone) DO UPDATE SET surge_bp = excluded.surge_bp, updated_at = excluded.updated_at",
            (zone, bp, ts),
        )
        conn.execute("RELEASE SAVEPOINT sp_set_surge")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_set_surge")
        conn.execute("RELEASE SAVEPOINT sp_set_surge")
        raise
    conn.commit()


def create_coupon(
    conn: sqlite3.Connection,
    code: str,
    kind: str,
    value: int,
    min_fare_cents: int,
    max_discount_cents: int,
    expires_at: float | None = None,
) -> None:
    if (schema_version(conn) or 0) < 3:
        raise FeatureUnavailable("create_coupon requires schema >= 3")
    code = _require_text(code, "code")
    if kind not in VALID_COUPON_KINDS or not _is_int(value) or value <= 0:
        raise InvalidCoupon(f"{kind}:{value}")
    if kind == "PCT" and value > 100:
        raise InvalidCoupon(f"PCT value {value}")
    if not _is_int(min_fare_cents) or min_fare_cents < 0:
        raise InvalidCoupon(f"min_fare_cents {min_fare_cents}")
    if not _is_int(max_discount_cents) or max_discount_cents < 0:
        raise InvalidCoupon(f"max_discount_cents {max_discount_cents}")
    exp: float | None = None
    if expires_at is not None:
        if not _is_number(expires_at):
            raise ValueError(f"expires_at must be a finite number: {expires_at!r}")
        exp = float(expires_at)
    conn.execute("SAVEPOINT sp_create_coupon")
    try:
        conn.execute(
            "INSERT INTO coupons (code, kind, value, min_fare_cents, max_discount_cents, expires_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (code, kind, value, min_fare_cents, max_discount_cents, exp),
        )
        conn.execute("RELEASE SAVEPOINT sp_create_coupon")
    except sqlite3.IntegrityError:
        conn.execute("ROLLBACK TO SAVEPOINT sp_create_coupon")
        conn.execute("RELEASE SAVEPOINT sp_create_coupon")
        raise DuplicateCoupon(code) from None
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_create_coupon")
        conn.execute("RELEASE SAVEPOINT sp_create_coupon")
        raise
    conn.commit()


def quote(
    conn: sqlite3.Connection,
    distance_m: int,
    duration_sec: int,
    zone: str,
    at: float,
    version: int | None = None,
    coupon_code: str | None = None,
) -> dict[str, int]:
    if not _is_int(distance_m) or distance_m <= 0 or distance_m > MAX_DISTANCE_M:
        raise InvalidDistance(str(distance_m))
    if not _is_int(duration_sec) or duration_sec < 0:
        raise InvalidDuration(str(duration_sec))
    zone = _require_text(zone, "zone")
    at_ts = _require_now(at, "at")
    current = schema_version(conn)
    ver = current if version is None else version
    if ver is None or not _is_int(ver) or ver not in VALID_VERSIONS:
        raise UnknownVersion(str(ver))
    if ver >= 3 and (current is None or current < 3):
        raise FeatureUnavailable("pricing version >= 3 requires schema >= 3")
    if coupon_code is not None:
        coupon_code = _require_text(coupon_code, "coupon_code")
        if ver < 3:
            raise FeatureUnavailable("coupons require pricing version >= 3")
    base_cents = BASE_FARE_CENTS
    distance_cents = (distance_m * PER_KM_CENTS + 999) // 1000
    if ver == 1:
        return {
            "version": 1,
            "base_cents": base_cents,
            "distance_cents": distance_cents,
            "time_cents": 0,
            "night_cents": 0,
            "surge_cents": 0,
            "discount_cents": 0,
            "final_cents": base_cents + distance_cents,
        }
    time_cents = ((duration_sec + 59) // 60) * PER_MIN_CENTS
    subtotal = base_cents + distance_cents + time_cents
    hour = int((at_ts % 86400) // 3600)
    is_night = hour >= NIGHT_START_HOUR or hour < NIGHT_END_HOUR
    night_cents = (subtotal * NIGHT_SURCHARGE_BP + 5000) // 10000 if is_night else 0
    if ver == 2:
        return {
            "version": 2,
            "base_cents": base_cents,
            "distance_cents": distance_cents,
            "time_cents": time_cents,
            "night_cents": night_cents,
            "surge_cents": 0,
            "discount_cents": 0,
            "final_cents": subtotal + night_cents,
        }
    row = conn.execute("SELECT surge_bp FROM zones WHERE zone = ?", (zone,)).fetchone()
    surge_bp = int(row[0]) if row is not None else SURGE_BASE_BP
    surge_cents = (subtotal * (surge_bp - SURGE_BASE_BP) + 5000) // 10000
    pre = subtotal + night_cents + surge_cents
    discount = 0
    if coupon_code is not None:
        coupon = conn.execute(
            "SELECT kind, value, min_fare_cents, max_discount_cents, expires_at, used "
            "FROM coupons WHERE code = ?",
            (coupon_code,),
        ).fetchone()
        if coupon is None:
            raise UnknownCoupon(coupon_code)
        kind, value, min_fare, max_disc, expires_at, used = coupon
        if expires_at is not None and float(expires_at) < at_ts:
            raise CouponExpired(coupon_code)
        if pre < int(min_fare):
            raise CouponMinSpend(f"{pre} < {int(min_fare)}")
        if int(used) == 1:
            raise CouponUsed(coupon_code)
        raw = int(value) if kind == "FIXED" else (pre * int(value) + 50) // 100
        if int(max_disc) > 0:
            raw = min(raw, int(max_disc))
        discount = max(0, raw)
    final_cents = max(pre - discount, MIN_FARE_CENTS)
    discount_cents = max(0, pre - final_cents)
    return {
        "version": ver,
        "base_cents": base_cents,
        "distance_cents": distance_cents,
        "time_cents": time_cents,
        "night_cents": night_cents,
        "surge_cents": surge_cents,
        "discount_cents": discount_cents,
        "final_cents": final_cents,
    }


def create_ride(
    conn: sqlite3.Connection,
    ride_id: str,
    rider_id: str,
    driver_id: str,
    distance_m: int,
    duration_sec: int,
    zone: str,
    now: float,
    version: int | None = None,
    coupon_code: str | None = None,
    scheduled_at: float | None = None,
) -> int:
    ride_id = _require_text(ride_id, "ride_id")
    rider_id = _require_text(rider_id, "rider_id")
    driver_id = _require_text(driver_id, "driver_id")
    zone = _require_text(zone, "zone")
    now_ts = _require_now(now)
    current = schema_version(conn)
    if current is None:
        raise UnknownVersion("schema not migrated")
    ver = current if version is None else version
    if not _is_int(ver) or ver not in VALID_VERSIONS:
        raise UnknownVersion(str(ver))
    if ver > current:
        raise FeatureUnavailable(f"pricing version {ver} requires schema >= {ver}")
    if conn.execute("SELECT 1 FROM rides WHERE ride_id = ?", (ride_id,)).fetchone() is not None:
        raise DuplicateRide(ride_id)
    scheduled_ts: float | None = None
    if scheduled_at is not None:
        if not _is_number(scheduled_at):
            raise ValueError(f"scheduled_at must be a finite number: {scheduled_at!r}")
        scheduled_ts = float(scheduled_at)
        if ver < 4:
            raise FeatureUnavailable("scheduling requires pricing version >= 4")
        if scheduled_ts <= now_ts:
            raise InvalidSchedule(f"{scheduled_ts} <= {now_ts}")
    at_ts = scheduled_ts if scheduled_ts is not None else now_ts
    q = quote(conn, distance_m, duration_sec, zone, at_ts, version=ver, coupon_code=coupon_code)
    status = "SCHEDULED" if scheduled_ts is not None else "ONGOING"
    conn.execute("SAVEPOINT sp_create_ride")
    try:
        conn.execute(
            "INSERT INTO rides (ride_id, rider_id, driver_id, zone, distance_m, duration_sec, "
            "scheduled_at, created_at, status, pricing_version, base_cents, distance_cents, time_cents, "
            "night_cents, surge_cents, discount_cents, final_cents, coupon_code) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                ride_id, rider_id, driver_id, zone, distance_m, duration_sec, scheduled_ts, now_ts,
                status, ver, q["base_cents"], q["distance_cents"], q["time_cents"], q["night_cents"],
                q["surge_cents"], q["discount_cents"], q["final_cents"], coupon_code,
            ),
        )
        conn.execute("RELEASE SAVEPOINT sp_create_ride")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_create_ride")
        conn.execute("RELEASE SAVEPOINT sp_create_ride")
        raise
    conn.commit()
    return int(q["final_cents"])


def complete_ride(conn: sqlite3.Connection, ride_id: str, now: float) -> int:
    ride_id = _require_text(ride_id, "ride_id")
    now_ts = _require_now(now)
    ride = conn.execute(
        "SELECT status, scheduled_at, coupon_code, final_cents, pricing_version, driver_id "
        "FROM rides WHERE ride_id = ?",
        (ride_id,),
    ).fetchone()
    if ride is None:
        raise UnknownRide(ride_id)
    status, scheduled_at, coupon_code, final_cents, pricing_version, driver_id = ride
    if status not in ("ONGOING", "SCHEDULED"):
        raise RideStateError(f"ride {ride_id} is {status}")
    if status == "SCHEDULED" and scheduled_at is not None and now_ts < float(scheduled_at):
        raise TooEarly(f"{now_ts} < {scheduled_at}")
    final = int(final_cents)
    conn.execute("SAVEPOINT sp_complete_ride")
    try:
        conn.execute(
            "UPDATE rides SET status = 'COMPLETED', completed_at = ? WHERE ride_id = ?",
            (now_ts, ride_id),
        )
        if coupon_code is not None:
            conn.execute("UPDATE coupons SET used = 1 WHERE code = ?", (coupon_code,))
        if int(pricing_version) >= 4:
            conn.execute(
                "INSERT OR IGNORE INTO driver_payouts (driver_id, ride_id, amount_cents, at) "
                "VALUES (?, ?, ?, ?)",
                (str(driver_id), ride_id, final * DRIVER_SHARE_PCT // 100, now_ts),
            )
        conn.execute("RELEASE SAVEPOINT sp_complete_ride")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_complete_ride")
        conn.execute("RELEASE SAVEPOINT sp_complete_ride")
        raise
    conn.commit()
    return final


def cancel_ride(conn: sqlite3.Connection, ride_id: str, by: str, now: float) -> int:
    if by not in VALID_CANCELLERS:
        raise ValueError(f"unknown canceller: {by!r}")
    ride_id = _require_text(ride_id, "ride_id")
    now_ts = _require_now(now)
    ride = conn.execute(
        "SELECT status, scheduled_at, created_at, pricing_version FROM rides WHERE ride_id = ?",
        (ride_id,),
    ).fetchone()
    if ride is None:
        raise UnknownRide(ride_id)
    status, scheduled_at, created_at, pricing_version = ride
    if status not in ("ONGOING", "SCHEDULED"):
        raise RideStateError(f"ride {ride_id} is {status}")
    fee = 0
    if int(pricing_version) >= 4 and by == "RIDER":
        if status == "SCHEDULED":
            if scheduled_at is None or float(scheduled_at) - now_ts < CANCEL_FREE_WINDOW_SEC:
                fee = CANCEL_FEE_CENTS
        elif now_ts - float(created_at) > CANCEL_FREE_WINDOW_SEC:
            fee = CANCEL_FEE_CENTS
    conn.execute("SAVEPOINT sp_cancel_ride")
    try:
        conn.execute(
            "UPDATE rides SET status = 'CANCELLED', cancelled_at = ?, cancel_fee_cents = ?, "
            "cancelled_by = ? WHERE ride_id = ?",
            (now_ts, fee, by, ride_id),
        )
        conn.execute("RELEASE SAVEPOINT sp_cancel_ride")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT sp_cancel_ride")
        conn.execute("RELEASE SAVEPOINT sp_cancel_ride")
        raise
    conn.commit()
    return fee


def driver_earnings(conn: sqlite3.Connection, driver_id: str) -> dict[str, int]:
    driver_id = _require_text(driver_id, "driver_id")
    current = schema_version(conn)
    if current is None:
        return {"trips": 0, "gross_cents": 0, "share_cents": 0}
    row = conn.execute(
        "SELECT COUNT(*), COALESCE(SUM(final_cents), 0) FROM rides "
        "WHERE driver_id = ? AND status = 'COMPLETED'",
        (driver_id,),
    ).fetchone()
    share = 0
    if current >= 4:
        share_row = conn.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM driver_payouts WHERE driver_id = ?",
            (driver_id,),
        ).fetchone()
        share = int(share_row[0])
    return {"trips": int(row[0]), "gross_cents": int(row[1]), "share_cents": share}


def compat_report(conn: sqlite3.Connection) -> dict[str, Any]:
    current = schema_version(conn)
    if current is None:
        return {
            "schema_version": None,
            "rides_by_version": {},
            "rides_by_status": {},
            "total_final_cents": 0,
        }
    by_version = {
        str(v): int(c)
        for v, c in conn.execute("SELECT pricing_version, COUNT(*) FROM rides GROUP BY pricing_version")
    }
    by_status = {
        str(s): int(c) for s, c in conn.execute("SELECT status, COUNT(*) FROM rides GROUP BY status")
    }
    total = int(conn.execute("SELECT COALESCE(SUM(final_cents), 0) FROM rides").fetchone()[0])
    return {
        "schema_version": current,
        "rides_by_version": by_version,
        "rides_by_status": by_status,
        "total_final_cents": total,
    }
