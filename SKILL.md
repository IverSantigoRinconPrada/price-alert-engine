---
name: price-alert-engine
description: Evaluate price and stock alert rules over periodic product snapshots with SQLite history, cooldown de-duplication, offline notifications and an importable n8n workflow. Use for price-drop or threshold alerts, stockout and back-in-stock detection, and new-product alerts.
---

# price-alert-engine — Skill Brief

Use this package to evaluate price/stock alert rules over periodic product
snapshots with SQLite history, cooldown de-duplication, and offline
notifications.

## Core API

- `price_alerts.rules.evaluate_watch(watch, previous, current, batch_id, timestamp)`
  — pure evaluators for `price_below_threshold`, `price_drop_pct`,
  `price_spike_pct`, `stockout`, `back_in_stock`, `new_product`.
- `price_alerts.engine.AlertEngine(db_path)` —
  `upsert_watch`, `load_watches_csv`,
  `evaluate_batch(batch_id, snapshots, now=...)` (idempotent per `batch_id`;
  cooldown per watch+rule), `get_alerts`, `summary_rows`.
- `price_alerts.notifiers` — `FileNotifier(outbox_dir)` (writes
  `notifications.jsonl` + `.eml` drafts), `build_slack_payload(event)`,
  `build_email_draft(event)`. `post_webhook(url, payload)` sends for real and
  must only be called with an explicitly configured URL.

## CLI

```bash
price-alerts demo
price-alerts evaluate --watches watches.csv --snapshots snapshots.csv --batch-id 2026-02-15 --db alerts.db --outbox outbox/
price-alerts report --db alerts.db --output alerts.xlsx
```

## Rules of thumb

- Always inject `now=` in tests/scripts for deterministic timestamps.
- Never re-process a `batch_id`; rely on idempotency instead of deleting rows.
- Keep notifications offline by default (file outbox); webhook POST is opt-in.
- Run `python -m pytest -q` before committing; the suite is fully offline.
