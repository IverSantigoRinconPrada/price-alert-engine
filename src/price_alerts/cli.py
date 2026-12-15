"""Command line interface: ``price-alerts demo|evaluate|report``."""

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from pathlib import Path

from .engine import REQUIRED_SNAPSHOT_COLUMNS, AlertEngine, _parse_dt, validate_csv_columns
from .notifiers import FileNotifier

# Demo seed data (2026).  Batch 2026-02-15 triggers, by construction:
#   AUR-100 price_below_threshold + price_drop_pct, KB-200 back_in_stock,
#   HUB-300 stockout, LAMP-400 new_product + price_below_threshold.
SAMPLE_WATCHES = [
    {"sku": "AUR-100", "product_name": "Aurora Wireless Headphones",
     "price_below_threshold": 80, "price_drop_pct": 10, "price_spike_pct": 15,
     "alert_on_stockout": True, "alert_on_back_in_stock": True,
     "alert_on_new_product": False, "cooldown_hours": 24},
    {"sku": "KB-200", "product_name": "KeyForge Mechanical Keyboard",
     "price_below_threshold": 50, "price_drop_pct": 10, "price_spike_pct": 20,
     "alert_on_stockout": True, "alert_on_back_in_stock": True,
     "alert_on_new_product": False, "cooldown_hours": 24},
    {"sku": "HUB-300", "product_name": "Orbit USB-C Hub",
     "price_below_threshold": 35, "price_drop_pct": 10, "price_spike_pct": 15,
     "alert_on_stockout": True, "alert_on_back_in_stock": True,
     "alert_on_new_product": False, "cooldown_hours": 24},
    {"sku": "LAMP-400", "product_name": "Lumen Desk Lamp",
     "price_below_threshold": 40, "price_drop_pct": 5, "price_spike_pct": 15,
     "alert_on_stockout": True, "alert_on_back_in_stock": True,
     "alert_on_new_product": True, "cooldown_hours": 24},
]

SAMPLE_BATCH_1 = [
    {"sku": "AUR-100", "product_name": "Aurora Wireless Headphones", "price": 99.00, "in_stock": True},
    {"sku": "KB-200", "product_name": "KeyForge Mechanical Keyboard", "price": 65.00, "in_stock": False},
    {"sku": "HUB-300", "product_name": "Orbit USB-C Hub", "price": 45.00, "in_stock": True},
]

SAMPLE_BATCH_2 = [
    {"sku": "AUR-100", "product_name": "Aurora Wireless Headphones", "price": 69.00, "in_stock": True},
    {"sku": "KB-200", "product_name": "KeyForge Mechanical Keyboard", "price": 62.00, "in_stock": True},
    {"sku": "HUB-300", "product_name": "Orbit USB-C Hub", "price": 44.00, "in_stock": False},
    {"sku": "LAMP-400", "product_name": "Lumen Desk Lamp", "price": 39.00, "in_stock": True},
]


def _print_summary(label, summary):
    print(f"{label} batch={summary['batch_id']} "
          f"snapshots={summary['snapshots_ingested']} "
          f"alerts={summary['alerts_generated']} "
          f"suppressed_cooldown={summary['suppressed_cooldown']} "
          f"idempotent={summary['idempotent']}")
    for rule_type, count in sorted(summary.get("by_type", {}).items()):
        print(f"  {rule_type}: {count}")


def write_report(db_path, output):
    """Write Alerts_Log / Watches / Summary sheets to an .xlsx workbook."""
    import pandas as pd

    engine = AlertEngine(db_path)
    try:
        alerts = pd.DataFrame(engine.get_alerts())
        watches = pd.DataFrame(engine.get_watches())
        summary = pd.DataFrame(engine.summary_rows())
    finally:
        engine.close()
    if alerts.empty:
        alerts = pd.DataFrame(columns=[
            "id", "sku", "product_name", "rule_type", "message", "batch_id",
            "created_at", "previous_price", "current_price",
            "previous_in_stock", "current_in_stock", "threshold"])
    output = str(output)
    Path(output).parent.mkdir(parents=True, exist_ok=True) if Path(output).parent != Path("") else None
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        alerts.to_excel(writer, sheet_name="Alerts_Log", index=False)
        watches.to_excel(writer, sheet_name="Watches", index=False)
        summary.to_excel(writer, sheet_name="Summary", index=False)
    return output


def load_snapshots_csv(path, batch_id=None):
    with open(path, newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        validate_csv_columns(
            reader.fieldnames, REQUIRED_SNAPSHOT_COLUMNS, "snapshots", str(path)
        )
        rows = list(reader)
    if batch_id and rows and "batch_id" in rows[0]:
        rows = [r for r in rows if str(r.get("batch_id")) == str(batch_id)]
    return rows


def _first_valid_timestamp(snapshots):
    """First parseable ``captured_at`` in a batch, else None (engine counts skips)."""
    for snap in snapshots or []:
        raw = snap.get("captured_at") if isinstance(snap, dict) else None
        if raw is not None and raw != "" and _parse_dt(raw) is not None:
            return str(raw)
    return None


def _notify_and_report(notifier, events):
    """Send via outbox; return success count and warn on recorded failures."""
    results = notifier.notify_all(events)
    failures = getattr(notifier, "failures", [])
    if failures:
        print(
            f"warning: {len(failures)} notification(s) failed; "
            f"see {Path(notifier.outbox_dir) / 'failures.jsonl'}",
            file=sys.stderr,
        )
    return [r for r in results if isinstance(r, dict) and r.get("eml")], failures


def run_demo(db_path="alerts.db", outbox_dir="outbox", report_path="alerts.xlsx"):
    engine = AlertEngine(db_path)
    notifier = FileNotifier(outbox_dir)
    try:
        engine.load_watches(SAMPLE_WATCHES)
        first = engine.evaluate_batch("2026-02-14", SAMPLE_BATCH_1, now="2026-02-14T09:00:00")
        second = engine.evaluate_batch("2026-02-15", SAMPLE_BATCH_2, now="2026-02-15T09:00:00")
        written, notify_failures = _notify_and_report(notifier, second.get("events", []))
    finally:
        engine.close()
    write_report(db_path, report_path)
    _print_summary("demo batch 1", first)
    _print_summary("demo batch 2", second)
    total_by_type = Counter(first.get("by_type", {}))
    total_by_type.update(second.get("by_type", {}))
    print(f"demo total_alerts={sum(total_by_type.values())}")
    for rule_type, count in sorted(total_by_type.items()):
        print(f"  {rule_type}: {count}")
    print(f"outbox files written: {len(written)} (outbox={outbox_dir})")
    print(f"report written: {report_path}")
    return {
        "first": first, "second": second,
        "by_type": dict(total_by_type),
        "total_alerts": sum(total_by_type.values()),
        "outbox_files": len(written),
        "notification_failures": len(notify_failures),
        "report": str(report_path),
    }


def cmd_demo(args):
    run_demo(db_path=args.db, outbox_dir=args.outbox, report_path=args.output)
    return 0


def cmd_evaluate(args):
    engine = AlertEngine(args.db)
    try:
        engine.load_watches_csv(args.watches)
        rows = load_snapshots_csv(args.snapshots)
        # Group by batch_id when the column exists and no explicit --batch-id given.
        if args.batch_id:
            snapshots = load_snapshots_csv(args.snapshots, batch_id=args.batch_id)
            groups = [(args.batch_id, snapshots)]
        elif rows and "batch_id" in rows[0]:
            grouped = {}
            for row in rows:
                grouped.setdefault(str(row.get("batch_id")), []).append(row)
            groups = sorted(grouped.items())
        else:
            groups = [(args.batch_id or "batch-1", rows)]
        notifier = FileNotifier(args.outbox) if args.outbox else None
        for batch_id, snapshots in groups:
            captured = _first_valid_timestamp(snapshots)
            summary = engine.evaluate_batch(batch_id, snapshots, now=captured)
            if notifier:
                _notify_and_report(notifier, summary.get("events", []))
            _print_summary("evaluate", summary)
    finally:
        engine.close()
    return 0


def cmd_report(args):
    write_report(args.db, args.output)
    print(f"report written: {args.output}")
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="price-alerts", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_demo = sub.add_parser("demo", help="Seed 2026 sample batches, evaluate, write outbox + report")
    p_demo.add_argument("--db", default="alerts.db")
    p_demo.add_argument("--outbox", default="outbox")
    p_demo.add_argument("--output", default="alerts.xlsx")
    p_demo.set_defaults(func=cmd_demo)

    p_eval = sub.add_parser("evaluate", help="Evaluate a snapshots CSV against watches CSV")
    p_eval.add_argument("--watches", required=True)
    p_eval.add_argument("--snapshots", required=True)
    p_eval.add_argument("--batch-id", default=None)
    p_eval.add_argument("--db", default="alerts.db")
    p_eval.add_argument("--outbox", default="outbox")
    p_eval.set_defaults(func=cmd_evaluate)

    p_rep = sub.add_parser("report", help="Write Alerts_Log/Watches/Summary to Excel")
    p_rep.add_argument("--db", default="alerts.db")
    p_rep.add_argument("--output", default="alerts.xlsx")
    p_rep.set_defaults(func=cmd_report)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
