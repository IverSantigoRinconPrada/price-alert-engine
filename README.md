# price-alert-engine

![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
![Version](https://img.shields.io/badge/version-0.1.0-blue)
![Tests](https://img.shields.io/badge/tests-pytest-brightgreen)
[![CI](https://github.com/IverSantigoRinconPrada/price-alert-engine/actions/workflows/ci.yml/badge.svg)](https://github.com/IverSantigoRinconPrada/price-alert-engine/actions/workflows/ci.yml)

A price and stock alert rule engine over periodic product snapshots. It watches
products, compares each new snapshot against the previous one per SKU, stores
history in SQLite, suppresses duplicates during a per-watch cooldown window,
and emits notifications to a local file outbox (JSONL + `.eml` drafts) with
Slack/email payload builders. Real webhook delivery is opt-in only.

- **Author:** Iver Santiago Rincon Prada
- **License:** MIT © 2026
- **Status:** v0.1.0

## Features

- Six pure, individually testable rule evaluators (see table below)
- SQLite history: `watches`, `snapshots` (unique per `batch_id` + SKU),
  `alerts_log`, and a `batches` registry
- **Idempotent batches** — re-running the same `batch_id` is a no-op
- **Cooldown de-duplication** — same watch + rule cannot re-fire within
  `cooldown_hours`
- **Deterministic clock injection** (`now=`) for reproducible tests and runs
- Multi-channel notification builders: Slack payload dict, `.eml` email draft,
  plus an offline `FileNotifier` outbox (`.jsonl` + `.eml` on disk)
- Optional real webhook POST, only when a URL is explicitly configured
- CLI with `demo`, `evaluate`, and `report` (Excel workbook) commands
- Sample 2026 data and an importable n8n dispatcher workflow
- Fully offline test suite — no real network sends

## Rules

| Rule | Condition | Watch fields |
|------|-----------|--------------|
| `price_below_threshold` | current price strictly below threshold | `price_below_threshold` |
| `price_drop_pct` | price fell by at least X% vs previous | `price_drop_pct` |
| `price_spike_pct` | price rose by at least X% vs previous | `price_spike_pct` |
| `stockout` | in-stock → out-of-stock transition | `alert_on_stockout` |
| `back_in_stock` | out-of-stock → in-stock transition | `alert_on_back_in_stock` |
| `new_product` | SKU appears with no previous snapshot | `alert_on_new_product` |

All rules also honour `cooldown_hours` (default 24) at the engine level.

## Quickstart

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   |   macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
pip install -e .

# Bundled demo: seeds the 2026-02-14 / 2026-02-15 batches, writes the
# outbox and alerts.xlsx, and prints counts by rule type.
price-alerts demo

# Or run the example scripts directly:
python examples/generate_sample_data.py --output-dir sample_data
python examples/run_demo.py
```

Evaluate your own data:

```bash
price-alerts evaluate --watches watches.csv --snapshots snapshots.csv \
  --batch-id 2026-02-15 --db alerts.db --outbox outbox/

price-alerts report --db alerts.db --output alerts.xlsx
```

`alerts.xlsx` contains three sheets: `Alerts_Log`, `Watches`, `Summary`.

### CSV formats

`watches.csv`:

```csv
sku,product_name,price_below_threshold,price_drop_pct,price_spike_pct,alert_on_stockout,alert_on_back_in_stock,alert_on_new_product,cooldown_hours
AUR-100,Aurora Wireless Headphones,80,10,15,true,true,false,24
```

`snapshots.csv`:

```csv
batch_id,sku,product_name,price,in_stock,captured_at
2026-02-14,AUR-100,Aurora Wireless Headphones,99.00,true,2026-02-14T09:00:00
2026-02-15,AUR-100,Aurora Wireless Headphones,69.00,true,2026-02-15T09:00:00
```

### Edge cases & validation

- **Missing CSV columns:** watches require `sku`; snapshots require
  `sku,price,in_stock`. A CSV missing any of them raises `ValueError`
  naming the missing column(s) — no bare `KeyError` deep in the engine.
  A header-only CSV is valid and evaluates as an empty batch (0 alerts).
- **Empty batch:** evaluating 0 snapshots ingests 0 rows, generates 0
  alerts, and still registers the `batch_id` (replays stay idempotent).
- **Cooldown boundary:** an event at exactly `cooldown_hours` after the
  previous one fires again (`elapsed >= cooldown`); one second before
  expiry it is suppressed.
- **Replay after reopen:** re-running a `batch_id` after closing and
  reopening the SQLite DB is still a no-op (`idempotent=True`).
- **Prices:** missing/non-numeric/NaN/infinite prices are treated as
  missing (`None`, stored as SQL `NULL`). Percentage rules need a
  previous price `> 0` (zero/negative baselines never divide by zero).
  A negative or zero current price is stored as-is and can fire
  `price_below_threshold` against a positive threshold.
- **Stock:** missing/`None`/empty `in_stock` is treated as out-of-stock
  (`False`) consistently in rules and engine storage.
- **Timestamps:** a snapshot row with a present but malformed
  `captured_at` is skipped (not ingested) and counted in the batch
  summary as `skipped_rows` / `skipped_invalid_timestamps`. A malformed
  batch clock (`now=`) instead raises `ValueError`, since no row can be
  evaluated without a valid evaluation time.
- **Notifier failures:** `FileNotifier.notify_all` attempts every event;
  failures are logged, appended to `outbox/failures.jsonl`, exposed via
  `FileNotifier.failures`, and returned as `{"ok": False, ...}` entries —
  never swallowed silently. `post_webhook` logs only scheme+host+exception
  type (never the full URL, which may carry a token) and re-raises.

## Demo results

With the bundled sample data the 2026-02-15 batch produces **6 alerts**:

| Rule | Count | Trigger |
|------|-------|---------|
| `price_below_threshold` | 2 | AUR-100 at 69.00 (< 80); LAMP-400 at 39.00 (< 40) |
| `price_drop_pct` | 1 | AUR-100 dropped 30.30% (99.00 → 69.00) |
| `stockout` | 1 | HUB-300 went out of stock |
| `back_in_stock` | 1 | KB-200 returned to stock |
| `new_product` | 1 | LAMP-400 tracked for the first time |

Notifications are written to `outbox/notifications.jsonl` (one record per
alert, including the Slack payload) and one `.eml` draft per alert. Nothing
is sent over the network unless you explicitly call `post_webhook(url, …)`.

## Library usage

```python
from price_alerts.engine import AlertEngine
from price_alerts.notifiers import FileNotifier, build_slack_payload, build_email_draft

engine = AlertEngine("alerts.db")
engine.upsert_watch({
    "sku": "AUR-100", "product_name": "Aurora Wireless Headphones",
    "price_below_threshold": 80, "price_drop_pct": 10, "cooldown_hours": 24,
})
engine.evaluate_batch("2026-02-14", [{"sku": "AUR-100", "price": 99, "in_stock": True}],
                      now="2026-02-14T09:00:00")
summary = engine.evaluate_batch("2026-02-15", [{"sku": "AUR-100", "price": 69, "in_stock": True}],
                                now="2026-02-15T09:00:00")
FileNotifier("outbox").notify_all(summary["events"])
print(build_slack_payload(summary["events"][0]))
print(build_email_draft(summary["events"][0]))
```

## n8n workflow

`workflows/n8n_price_alert_dispatcher.json` is an importable n8n workflow:
**Schedule Trigger → HTTP Request** (POST to a local bridge endpoint such as
`http://localhost:8080/evaluate`) **→ IF** (`alerts_generated > 0`) **→ Slack**
and **Gmail** in parallel. Configure the bridge credentials/endpoints after
importing.

## Project layout

```
src/price_alerts/   rules.py · engine.py · notifiers.py · cli.py
examples/           generate_sample_data.py · run_demo.py
workflows/          n8n_price_alert_dispatcher.json
tests/              offline pytest suite
```

## Testing

```bash
python -m pytest -q
```

The suite covers every rule trigger, batch idempotency, cooldown suppression
and expiry, payload builders, the file outbox, the CLI end-to-end (demo,
evaluate, report), sample-data generation, and n8n workflow validity. All
tests run offline; webhook POSTs are mocked.

## License

MIT © 2026 Iver Santiago Rincon Prada — see [LICENSE](LICENSE).
