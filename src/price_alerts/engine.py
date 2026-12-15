"""SQLite-backed alert engine.

Stores watches, periodic snapshots and the alerts log in SQLite and evaluates
each new batch against the previous snapshot per SKU.

Guarantees:
* Idempotency - a ``batch_id`` is processed at most once.  Re-running the same
  batch is a no-op (returns ``idempotent=True`` with zero new alerts).
* Cooldown - the same watch + rule cannot fire again within the watch's
  ``cooldown_hours`` window; suppressed candidates are counted, not stored.
* Determinism - callers inject the clock via ``now=`` so tests are stable.
* Validation - CSV loaders reject missing required columns by name;
  snapshot rows with a malformed ``captured_at`` are skipped and counted
  (``skipped_invalid_timestamps``) instead of being stored.
"""

from __future__ import annotations

import csv
import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from .rules import evaluate_watch, parse_bool


def _to_float(value, default=None):
    # Missing/non-numeric/non-finite numbers become ``default`` (documented
    # coercion, e.g. a NaN price is stored as NULL rather than crashing).
    if value is None or value == "":
        return default
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


REQUIRED_WATCH_COLUMNS = frozenset({"sku"})
REQUIRED_SNAPSHOT_COLUMNS = frozenset({"sku", "price", "in_stock"})


def validate_csv_columns(fieldnames, required, kind, path=""):
    """Raise ``ValueError`` naming any required CSV columns that are absent."""
    present = {(name or "").strip() for name in (fieldnames or [])}
    missing = sorted(set(required) - present)
    if missing:
        where = f" {path}" if path else ""
        raise ValueError(
            f"{kind} CSV{where} is missing required column(s): {', '.join(missing)}"
        )
    return True


def _to_bool_int(value, default=False):
    return 1 if parse_bool(value, default=default) else 0


def normalize_now(now=None):
    """Return an ISO-8601 string for ``now`` (datetime, str or None)."""
    if now is None:
        return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    if isinstance(now, datetime):
        return now.replace(tzinfo=None).isoformat(timespec="seconds") if now.tzinfo else now.isoformat(timespec="seconds")
    return str(now)


def _parse_dt(text):
    if text is None:
        return None
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


SCHEMA = """
CREATE TABLE IF NOT EXISTS watches (
    sku TEXT PRIMARY KEY,
    product_name TEXT NOT NULL DEFAULT '',
    price_below_threshold REAL,
    price_drop_pct REAL,
    price_spike_pct REAL,
    alert_on_stockout INTEGER NOT NULL DEFAULT 1,
    alert_on_back_in_stock INTEGER NOT NULL DEFAULT 1,
    alert_on_new_product INTEGER NOT NULL DEFAULT 0,
    cooldown_hours REAL NOT NULL DEFAULT 24
);
CREATE TABLE IF NOT EXISTS batches (
    batch_id TEXT PRIMARY KEY,
    processed_at TEXT NOT NULL,
    snapshots_ingested INTEGER NOT NULL DEFAULT 0,
    alerts_generated INTEGER NOT NULL DEFAULT 0,
    suppressed_cooldown INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    sku TEXT NOT NULL,
    product_name TEXT NOT NULL DEFAULT '',
    price REAL,
    in_stock INTEGER NOT NULL DEFAULT 0,
    captured_at TEXT NOT NULL DEFAULT '',
    UNIQUE(batch_id, sku)
);
CREATE TABLE IF NOT EXISTS alerts_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL,
    product_name TEXT NOT NULL DEFAULT '',
    rule_type TEXT NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    batch_id TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    previous_price REAL,
    current_price REAL,
    previous_in_stock INTEGER,
    current_in_stock INTEGER,
    threshold REAL
);
CREATE INDEX IF NOT EXISTS idx_alerts_sku_rule ON alerts_log(sku, rule_type, created_at);
CREATE INDEX IF NOT EXISTS idx_snapshots_sku ON snapshots(sku, batch_id);
"""


class AlertEngine:
    """Evaluate snapshot batches against watches and persist history."""

    def __init__(self, db_path="alerts.db"):
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def close(self):
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    # -- watches ---------------------------------------------------------
    def upsert_watch(self, watch):
        sku = str(watch.get("sku", "")).strip()
        if not sku:
            raise ValueError("watch requires a non-empty 'sku'")
        self.conn.execute(
            """
            INSERT INTO watches (sku, product_name, price_below_threshold, price_drop_pct,
                                 price_spike_pct, alert_on_stockout, alert_on_back_in_stock,
                                 alert_on_new_product, cooldown_hours)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(sku) DO UPDATE SET
                product_name=excluded.product_name,
                price_below_threshold=excluded.price_below_threshold,
                price_drop_pct=excluded.price_drop_pct,
                price_spike_pct=excluded.price_spike_pct,
                alert_on_stockout=excluded.alert_on_stockout,
                alert_on_back_in_stock=excluded.alert_on_back_in_stock,
                alert_on_new_product=excluded.alert_on_new_product,
                cooldown_hours=excluded.cooldown_hours
            """,
            (
                sku,
                str(watch.get("product_name") or watch.get("name") or ""),
                _to_float(watch.get("price_below_threshold", watch.get("price_below"))),
                _to_float(watch.get("price_drop_pct", watch.get("drop_pct"))),
                _to_float(watch.get("price_spike_pct", watch.get("spike_pct"))),
                _to_bool_int(watch.get("alert_on_stockout", True), default=True),
                _to_bool_int(watch.get("alert_on_back_in_stock", True), default=True),
                _to_bool_int(watch.get("alert_on_new_product", False), default=False),
                _to_float(watch.get("cooldown_hours"), default=24.0) or 0.0,
            ),
        )
        self.conn.commit()
        return sku

    add_watch = upsert_watch

    def load_watches(self, watches):
        return [self.upsert_watch(w) for w in watches]

    def load_watches_csv(self, path):
        with open(path, newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            validate_csv_columns(
                reader.fieldnames, REQUIRED_WATCH_COLUMNS, "watches", str(path)
            )
            rows = list(reader)
        return self.load_watches(rows)

    def get_watches(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM watches ORDER BY sku")]

    def _watch_dict(self, row):
        return {
            "sku": row["sku"],
            "product_name": row["product_name"],
            "price_below_threshold": row["price_below_threshold"],
            "price_drop_pct": row["price_drop_pct"],
            "price_spike_pct": row["price_spike_pct"],
            "alert_on_stockout": bool(row["alert_on_stockout"]),
            "alert_on_back_in_stock": bool(row["alert_on_back_in_stock"]),
            "alert_on_new_product": bool(row["alert_on_new_product"]),
            "cooldown_hours": row["cooldown_hours"],
        }

    # -- snapshots / batches ---------------------------------------------
    def batch_exists(self, batch_id):
        row = self.conn.execute("SELECT 1 FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
        return row is not None

    def get_snapshots(self, sku=None):
        if sku:
            rows = self.conn.execute("SELECT * FROM snapshots WHERE sku = ? ORDER BY id", (sku,))
        else:
            rows = self.conn.execute("SELECT * FROM snapshots ORDER BY id")
        return [dict(r) for r in rows]

    def _previous_snapshot(self, sku):
        row = self.conn.execute(
            "SELECT * FROM snapshots WHERE sku = ? ORDER BY id DESC LIMIT 1", (sku,)
        ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["in_stock"] = bool(data["in_stock"])
        return data

    def _in_cooldown(self, sku, rule_type, cooldown_hours, now_dt):
        if cooldown_hours is None or cooldown_hours <= 0 or now_dt is None:
            return False
        row = self.conn.execute(
            "SELECT created_at FROM alerts_log WHERE sku = ? AND rule_type = ? "
            "ORDER BY created_at DESC, id DESC LIMIT 1",
            (sku, rule_type),
        ).fetchone()
        if row is None:
            return False
        last = _parse_dt(row["created_at"])
        if last is None:
            return False
        return (now_dt - last).total_seconds() < float(cooldown_hours) * 3600.0

    def evaluate_batch(self, batch_id, snapshots, now=None, watches=None):
        """Evaluate one snapshot batch.  Re-running ``batch_id`` is a no-op.

        Edge semantics: an empty ``snapshots`` iterable ingests 0 rows and
        generates 0 alerts cleanly.  A malformed ``now`` raises ``ValueError``.
        A row whose present ``captured_at`` is not ISO-8601 is skipped (not
        ingested, no alerts) and counted in ``skipped_rows`` /
        ``skipped_invalid_timestamps``; rows with an empty/missing SKU are
        likewise skipped and counted in ``skipped_rows``.  Negative prices
        are stored as-is, zero/NaN/infinite/missing prices follow the rule
        semantics in :mod:`price_alerts.rules`, and missing/``None``
        ``in_stock`` is treated as out-of-stock.
        """
        batch_id = str(batch_id)
        now_text = normalize_now(now)
        now_dt = _parse_dt(now_text)
        if now_dt is None:
            raise ValueError(
                f"evaluate_batch requires a valid ISO-8601 'now' timestamp, got {now_text!r}"
            )
        summary = {
            "batch_id": batch_id,
            "processed_at": now_text,
            "idempotent": False,
            "snapshots_ingested": 0,
            "alerts_generated": 0,
            "suppressed_cooldown": 0,
            "skipped_rows": 0,
            "skipped_invalid_timestamps": 0,
            "by_type": {},
            "events": [],
        }
        if self.batch_exists(batch_id):
            summary["idempotent"] = True
            return summary
        if watches:
            self.load_watches(watches)

        watch_rows = {r["sku"]: self._watch_dict(r) for r in
                      self.conn.execute("SELECT * FROM watches")}
        events = []
        suppressed = 0
        skipped_rows = 0
        skipped_invalid_timestamps = 0
        for snap in snapshots or []:
            if snap is None or not hasattr(snap, "get"):
                skipped_rows += 1
                continue
            sku = str(snap.get("sku", "")).strip()
            if not sku:
                skipped_rows += 1
                continue
            captured_raw = snap.get("captured_at")
            if captured_raw is not None and captured_raw != "":
                if _parse_dt(captured_raw) is None:
                    skipped_rows += 1
                    skipped_invalid_timestamps += 1
                    continue
            current = {
                "sku": sku,
                "product_name": str(snap.get("product_name") or snap.get("name") or ""),
                "price": _to_float(snap.get("price")),
                "in_stock": parse_bool(snap.get("in_stock"), default=False),
            }
            previous = self._previous_snapshot(sku)
            watch = watch_rows.get(sku)
            candidates = []
            if watch is not None:
                candidates = evaluate_watch(
                    watch, previous, current, batch_id=batch_id, timestamp=now_text
                )
            for event in candidates:
                cooldown = watch.get("cooldown_hours", 24) if watch else 24
                if self._in_cooldown(sku, event["rule_type"], cooldown, now_dt):
                    suppressed += 1
                    continue
                # Insert immediately so a duplicate rule in the same batch
                # is also subject to cooldown bookkeeping consistently.
                self.conn.execute(
                    """
                    INSERT INTO alerts_log (sku, product_name, rule_type, message, batch_id,
                        created_at, previous_price, current_price, previous_in_stock,
                        current_in_stock, threshold)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sku, event["product_name"], event["rule_type"], event["message"],
                        batch_id, now_text, event["previous_price"], event["current_price"],
                        None if event["previous_in_stock"] is None else int(event["previous_in_stock"]),
                        None if event["current_in_stock"] is None else int(event["current_in_stock"]),
                        event["threshold"],
                    ),
                )
                events.append(event)
            self.conn.execute(
                """
                INSERT INTO snapshots (batch_id, sku, product_name, price, in_stock, captured_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(batch_id, sku) DO NOTHING
                """,
                (batch_id, sku, current["product_name"], current["price"],
                 int(current["in_stock"]), str(snap.get("captured_at") or now_text)),
            )
            summary["snapshots_ingested"] += 1

        by_type = {}
        for event in events:
            by_type[event["rule_type"]] = by_type.get(event["rule_type"], 0) + 1
        summary["alerts_generated"] = len(events)
        summary["suppressed_cooldown"] = suppressed
        summary["skipped_rows"] = skipped_rows
        summary["skipped_invalid_timestamps"] = skipped_invalid_timestamps
        summary["by_type"] = by_type
        summary["events"] = events
        self.conn.execute(
            "INSERT INTO batches (batch_id, processed_at, snapshots_ingested, alerts_generated, suppressed_cooldown) "
            "VALUES (?, ?, ?, ?, ?)",
            (batch_id, now_text, summary["snapshots_ingested"], len(events), suppressed),
        )
        self.conn.commit()
        return summary

    # -- reporting ---------------------------------------------------------
    def get_alerts(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM alerts_log ORDER BY id")]

    def get_batches(self):
        return [dict(r) for r in self.conn.execute("SELECT * FROM batches ORDER BY processed_at, batch_id")]

    def summary_rows(self):
        alerts = self.get_alerts()
        batches = self.get_batches()
        by_type = {}
        by_sku = {}
        for alert in alerts:
            by_type[alert["rule_type"]] = by_type.get(alert["rule_type"], 0) + 1
            by_sku[alert["sku"]] = by_sku.get(alert["sku"], 0) + 1
        rows = [
            {"metric": "total_alerts", "value": len(alerts)},
            {"metric": "batches_processed", "value": len(batches)},
            {"metric": "watches_tracked", "value": len(self.get_watches())},
            {"metric": "snapshots_ingested",
             "value": sum(b["snapshots_ingested"] for b in batches)},
            {"metric": "suppressed_cooldown",
             "value": sum(b["suppressed_cooldown"] for b in batches)},
        ]
        rows.extend({"metric": f"alerts_{k}", "value": v} for k, v in sorted(by_type.items()))
        rows.extend({"metric": f"sku_{k}", "value": v} for k, v in sorted(by_sku.items()))
        return rows


# Aliases for convenience / discoverability.
PriceAlertEngine = AlertEngine
Engine = AlertEngine
