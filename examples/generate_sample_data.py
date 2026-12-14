"""Generate the 2026 sample watches/snapshots CSVs.

Batch ``2026-02-14`` is the baseline; batch ``2026-02-15`` triggers a price
drop + below-threshold alert (AUR-100), a back-in-stock alert (KB-200), a
stockout (HUB-300) and a new-product + below-threshold alert (LAMP-400).
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

WATCHES = [
    {"sku": "AUR-100", "product_name": "Aurora Wireless Headphones",
     "price_below_threshold": 80, "price_drop_pct": 10, "price_spike_pct": 15,
     "alert_on_stockout": "true", "alert_on_back_in_stock": "true",
     "alert_on_new_product": "false", "cooldown_hours": 24},
    {"sku": "KB-200", "product_name": "KeyForge Mechanical Keyboard",
     "price_below_threshold": 50, "price_drop_pct": 10, "price_spike_pct": 20,
     "alert_on_stockout": "true", "alert_on_back_in_stock": "true",
     "alert_on_new_product": "false", "cooldown_hours": 24},
    {"sku": "HUB-300", "product_name": "Orbit USB-C Hub",
     "price_below_threshold": 35, "price_drop_pct": 10, "price_spike_pct": 15,
     "alert_on_stockout": "true", "alert_on_back_in_stock": "true",
     "alert_on_new_product": "false", "cooldown_hours": 24},
    {"sku": "LAMP-400", "product_name": "Lumen Desk Lamp",
     "price_below_threshold": 40, "price_drop_pct": 5, "price_spike_pct": 15,
     "alert_on_stockout": "true", "alert_on_back_in_stock": "true",
     "alert_on_new_product": "true", "cooldown_hours": 24},
]

SNAPSHOTS = [
    {"batch_id": "2026-02-14", "sku": "AUR-100", "product_name": "Aurora Wireless Headphones",
     "price": "99.00", "in_stock": "true", "captured_at": "2026-02-14T09:00:00"},
    {"batch_id": "2026-02-14", "sku": "KB-200", "product_name": "KeyForge Mechanical Keyboard",
     "price": "65.00", "in_stock": "false", "captured_at": "2026-02-14T09:00:00"},
    {"batch_id": "2026-02-14", "sku": "HUB-300", "product_name": "Orbit USB-C Hub",
     "price": "45.00", "in_stock": "true", "captured_at": "2026-02-14T09:00:00"},
    {"batch_id": "2026-02-15", "sku": "AUR-100", "product_name": "Aurora Wireless Headphones",
     "price": "69.00", "in_stock": "true", "captured_at": "2026-02-15T09:00:00"},
    {"batch_id": "2026-02-15", "sku": "KB-200", "product_name": "KeyForge Mechanical Keyboard",
     "price": "62.00", "in_stock": "true", "captured_at": "2026-02-15T09:00:00"},
    {"batch_id": "2026-02-15", "sku": "HUB-300", "product_name": "Orbit USB-C Hub",
     "price": "44.00", "in_stock": "false", "captured_at": "2026-02-15T09:00:00"},
    {"batch_id": "2026-02-15", "sku": "LAMP-400", "product_name": "Lumen Desk Lamp",
     "price": "39.00", "in_stock": "true", "captured_at": "2026-02-15T09:00:00"},
]


def generate(output_dir="sample_data"):
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    watches_path = out / "watches.csv"
    snapshots_path = out / "snapshots.csv"
    with watches_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(WATCHES[0].keys()))
        writer.writeheader()
        writer.writerows(WATCHES)
    with snapshots_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(SNAPSHOTS[0].keys()))
        writer.writeheader()
        writer.writerows(SNAPSHOTS)
    return {"watches": str(watches_path), "snapshots": str(snapshots_path)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", default="sample_data")
    args = parser.parse_args(argv)
    paths = generate(args.output_dir)
    print(f"watches written: {paths['watches']}")
    print(f"snapshots written: {paths['snapshots']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
