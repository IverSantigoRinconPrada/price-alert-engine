"""Staff QA/security audit edge cases (offline; no real webhook sends).

Covers: CSV column validation, empty batches, exact cooldown boundary,
batch replay after DB reopen, negative/zero/NaN prices and null stock,
malformed timestamps (row skipped+counted; malformed ``now`` raises),
recorded notifier failures, and tracked-file secret/username hygiene.
"""

import json
import logging
from pathlib import Path

import pytest

import price_alerts.notifiers as notifiers
from price_alerts.cli import load_snapshots_csv, main
from price_alerts.engine import AlertEngine
from price_alerts.notifiers import FileNotifier, build_slack_payload, post_webhook
from price_alerts.rules import evaluate_watch

ROOT = Path(__file__).resolve().parents[1]


def watch(**overrides):
    base = {
        "sku": "AUR-100", "product_name": "Aurora Wireless Headphones",
        "price_below_threshold": 80, "price_drop_pct": 10, "price_spike_pct": 15,
        "alert_on_stockout": True, "alert_on_back_in_stock": True,
        "alert_on_new_product": True, "cooldown_hours": 24,
    }
    base.update(overrides)
    return base


def snap(price, in_stock=True, **extra):
    row = {"sku": "AUR-100", "product_name": "Aurora Wireless Headphones",
           "price": price, "in_stock": in_stock}
    row.update(extra)
    return row


def make_engine(tmp_path, name="alerts.db"):
    engine = AlertEngine(tmp_path / name)
    engine.upsert_watch(watch())
    return engine


# -- CSV column validation ---------------------------------------------------

def test_watches_csv_missing_sku_column_names_missing_column(tmp_path):
    bad = tmp_path / "watches.csv"
    bad.write_text("product_name,price_below_threshold\nWidget,80\n", encoding="utf-8")
    engine = AlertEngine(tmp_path / "a.db")
    with pytest.raises(ValueError) as excinfo:
        engine.load_watches_csv(bad)
    assert not isinstance(excinfo.value, KeyError)
    assert "sku" in str(excinfo.value)
    assert "missing required column" in str(excinfo.value)
    engine.close()


def test_snapshots_csv_missing_columns_named_by_loader_and_cli(tmp_path):
    bad = tmp_path / "snapshots.csv"
    bad.write_text("sku\nAUR-100\n", encoding="utf-8")
    with pytest.raises(ValueError) as excinfo:
        load_snapshots_csv(bad)
    message = str(excinfo.value)
    assert "missing required column" in message
    assert "price" in message and "in_stock" in message

    watches = tmp_path / "watches.csv"
    watches.write_text("sku,product_name\nAUR-100,Widget\n", encoding="utf-8")
    with pytest.raises(ValueError) as cli_exc:
        main(["evaluate", "--watches", str(watches), "--snapshots", str(bad),
              "--db", str(tmp_path / "b.db"), "--outbox", str(tmp_path / "out")])
    assert "price" in str(cli_exc.value)


def test_repo_hygiene_gitignore_username_and_no_real_webhooks():
    gitignore = (ROOT / ".gitignore").read_text(encoding="utf-8")
    for entry in (".venv/", "__pycache__/", "*.db", "*.sqlite", "*.sqlite3",
                  "dist/", "build/", "*.egg-info/", ".env", ".DS_Store", "*.xlsx"):
        assert entry in gitignore

    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "https://github.com/IverSantigoRinconPrada/price-alert-engine" in pyproject
    for text in (pyproject, readme):
        assert "soyangusmacgyver" not in text
        assert "IverSantiagoRinconPrada" not in text

    scanned = [ROOT / "README.md", ROOT / "pyproject.toml"]
    scanned += list((ROOT / "src").rglob("*.py"))
    scanned += list((ROOT / "examples").rglob("*.py"))
    scanned += list((ROOT / "workflows").rglob("*.json"))
    for path in scanned:
        text = path.read_text(encoding="utf-8")
        assert "hooks.slack.com" not in text, path
        assert "discord.com/api/webhooks" not in text, path
        assert "C:\\Users" not in text, path


# -- Empty batches -------------------------------------------------------------

def test_empty_snapshot_batch_evaluates_cleanly_zero_alerts(tmp_path):
    engine = make_engine(tmp_path)
    summary = engine.evaluate_batch("empty-1", [], now="2026-02-14T09:00:00")
    assert summary["snapshots_ingested"] == 0
    assert summary["alerts_generated"] == 0
    assert summary["events"] == []
    assert summary["skipped_rows"] == 0
    assert engine.batch_exists("empty-1")
    engine.close()


def test_header_only_snapshots_csv_evaluates_cleanly_via_cli(tmp_path):
    watches = tmp_path / "watches.csv"
    watches.write_text("sku,product_name\nAUR-100,Widget\n", encoding="utf-8")
    snapshots = tmp_path / "snapshots.csv"
    snapshots.write_text("sku,price,in_stock\n", encoding="utf-8")
    assert load_snapshots_csv(snapshots) == []
    assert main(["evaluate", "--watches", str(watches), "--snapshots", str(snapshots),
                 "--batch-id", "empty-cli", "--db", str(tmp_path / "c.db"),
                 "--outbox", str(tmp_path / "out")]) == 0


# -- Cooldown boundary & replay after reopen -----------------------------------

def test_cooldown_exact_expiry_fires_one_second_before_suppresses(tmp_path):
    engine = make_engine(tmp_path)
    engine.evaluate_batch("b1", [snap(99)], now="2026-02-14T09:00:00")
    engine.evaluate_batch("b2", [snap(69)], now="2026-02-15T09:00:00")
    before = engine.evaluate_batch("b3", [snap(68)], now="2026-02-16T08:59:59")
    assert before["alerts_generated"] == 0
    assert before["suppressed_cooldown"] == 1
    exact = engine.evaluate_batch("b4", [snap(68)], now="2026-02-16T09:00:00")
    assert exact["alerts_generated"] == 1
    assert exact["by_type"] == {"price_below_threshold": 1}
    engine.close()


def test_batch_replay_after_close_reopen_is_noop(tmp_path):
    db_path = tmp_path / "reopen.db"
    engine = make_engine(tmp_path, "reopen.db")
    engine.evaluate_batch("b1", [snap(99)], now="2026-02-14T09:00:00")
    engine.evaluate_batch("b2", [snap(69)], now="2026-02-15T09:00:00")
    engine.close()

    reopened = AlertEngine(db_path)
    replay = reopened.evaluate_batch("b2", [snap(69)], now="2026-02-20T09:00:00")
    assert replay["idempotent"] is True
    assert replay["alerts_generated"] == 0
    # b1 fires new_product (watch enables it), b2 fires below+drop.
    assert len(reopened.get_alerts()) == 3
    assert len(reopened.get_snapshots()) == 2
    reopened.close()


# -- Negative/zero/NaN prices and null stock -----------------------------------

def test_zero_and_negative_baseline_pct_rules_do_not_fire_or_crash():
    pct_only = watch(price_below_threshold=None, alert_on_new_product=False)
    # Zero previous: no division by zero, no spike/drop.
    assert evaluate_watch(pct_only, snap(0), snap(50)) == []
    assert evaluate_watch(pct_only, snap(0), snap(50)) == []
    # Negative previous: documented as no meaningful % baseline.
    events = evaluate_watch(pct_only, snap(-10), snap(5))
    assert [e["rule_type"] for e in events] == []
    # Negative current vs positive previous: stored semantics, fires below/drop.
    neg = evaluate_watch(watch(alert_on_new_product=False), snap(100), snap(-5))
    assert {e["rule_type"] for e in neg} == {"price_below_threshold", "price_drop_pct"}


def test_nan_and_inf_prices_treated_as_missing_without_crash():
    pct_only = watch(price_below_threshold=None, alert_on_new_product=False)
    assert evaluate_watch(pct_only, snap(float("nan")), snap(50)) == []
    assert evaluate_watch(pct_only, snap(100), snap(float("inf"))) == []
    assert evaluate_watch(pct_only, snap(100), snap(float("nan"))) == []


def test_null_stock_values_treated_as_out_of_stock_without_crash(tmp_path):
    no_new = watch(alert_on_new_product=False)
    assert evaluate_watch(no_new, snap(100, None), snap(100, None)) == []
    assert [e["rule_type"] for e in evaluate_watch(no_new, snap(100, None), snap(100, True))] == ["back_in_stock"]
    assert [e["rule_type"] for e in evaluate_watch(no_new, snap(100, True), snap(100, None))] == ["stockout"]

    engine = make_engine(tmp_path)
    engine.evaluate_batch("b1", [snap(99, True)], now="2026-02-14T09:00:00")
    out = engine.evaluate_batch("b2", [snap(99, None)], now="2026-02-15T09:00:00")
    assert out["by_type"] == {"stockout": 1}
    stored = engine.get_snapshots()[-1]
    assert stored["in_stock"] == 0
    # NaN price through the engine: stored as NULL, no crash. The only
    # alert is back_in_stock (previous null stock stored as out-of-stock);
    # no price rule fires off a missing price.
    nan_batch = engine.evaluate_batch("b3", [snap(float("nan"), True)], now="2026-02-16T09:00:00")
    assert nan_batch["by_type"] == {"back_in_stock": 1}
    assert engine.get_snapshots()[-1]["price"] is None
    engine.close()


def test_negative_price_through_engine_recorded_without_crash(tmp_path):
    engine = make_engine(tmp_path)
    engine.evaluate_batch("b1", [snap(99)], now="2026-02-14T09:00:00")
    summary = engine.evaluate_batch("b2", [snap(-5)], now="2026-02-15T09:00:00")
    assert {e["rule_type"] for e in summary["events"]} == {
        "price_below_threshold", "price_drop_pct"
    }
    assert all(a["current_price"] == -5.0 for a in engine.get_alerts()
               if a["rule_type"] in ("price_below_threshold", "price_drop_pct"))
    engine.close()


# -- Malformed timestamps --------------------------------------------------------

def test_malformed_captured_at_row_skipped_and_counted(tmp_path):
    engine = make_engine(tmp_path)
    engine.upsert_watch(watch(sku="KB-200", product_name="KeyForge Mechanical Keyboard"))
    rows = [
        snap(99, captured_at="2026-02-14T09:00:00"),
        {"sku": "KB-200", "product_name": "KeyForge Mechanical Keyboard",
         "price": 65, "in_stock": True, "captured_at": "NOT-A-DATE"},
    ]
    summary = engine.evaluate_batch("b1", rows, now="2026-02-14T09:00:00")
    assert summary["snapshots_ingested"] == 1
    assert summary["skipped_rows"] == 1
    assert summary["skipped_invalid_timestamps"] == 1
    assert [s["sku"] for s in engine.get_snapshots()] == ["AUR-100"]
    engine.close()


def test_malformed_now_raises_and_registers_nothing(tmp_path):
    engine = make_engine(tmp_path)
    with pytest.raises(ValueError, match="now"):
        engine.evaluate_batch("bad-now", [snap(99)], now="garbage")
    assert not engine.batch_exists("bad-now")
    assert engine.get_snapshots() == []
    assert engine.get_alerts() == []
    engine.close()


# -- Notifier failure recording ----------------------------------------------------

EVENT = {
    "sku": "AUR-100", "product_name": "Aurora Wireless Headphones",
    "rule_type": "price_drop_pct", "message": "dropped",
    "batch_id": "2026-02-15", "timestamp": "2026-02-15T09:00:00",
    "previous_price": 99.0, "current_price": 69.0,
    "previous_in_stock": True, "current_in_stock": True, "threshold": 10.0,
}


def test_file_notifier_failure_recorded_others_still_sent(tmp_path, monkeypatch, caplog):
    outbox = tmp_path / "outbox"
    notifier = FileNotifier(outbox)
    real_notify = notifier.notify
    calls = {"count": 0}

    def flaky(event):
        calls["count"] += 1
        if calls["count"] == 2:
            raise RuntimeError("disk boom")
        return real_notify(event)

    monkeypatch.setattr(notifier, "notify", flaky)
    with caplog.at_level(logging.ERROR):
        results = notifier.notify_all([EVENT, EVENT, EVENT])
    assert calls["count"] == 3  # later events still attempted
    assert len(results) == 3
    assert results[0].get("eml") and results[2].get("eml")
    assert results[1]["ok"] is False
    assert "RuntimeError" in results[1]["error"] and "disk boom" in results[1]["error"]
    assert len(notifier.failures) == 1
    assert "FileNotifier failed" in caplog.text
    lines = (outbox / "failures.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["sku"] == "AUR-100"
    assert "disk boom" in record["error"]


def test_file_notifier_raise_on_failure_after_recording(tmp_path, monkeypatch):
    notifier = FileNotifier(tmp_path / "outbox")
    monkeypatch.setattr(notifier, "notify", lambda event: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError, match="notification"):
        notifier.notify_all([EVENT], raise_on_failure=True)
    assert len(notifier.failures) == 1
    assert (tmp_path / "outbox" / "failures.jsonl").exists()


def test_post_webhook_failure_logged_redacted_and_reraised(monkeypatch, caplog):
    def raising_post(url, json=None, timeout=None):
        raise RuntimeError("connect failed SECRETTOKEN")

    monkeypatch.setattr(notifiers.requests, "post", raising_post)
    with caplog.at_level(logging.ERROR):
        with pytest.raises(RuntimeError):
            post_webhook("https://hooks.example.com/services/SECRETTOKEN", {"text": "hi"})
    assert "hooks.example.com" in caplog.text
    assert "SECRETTOKEN" not in caplog.text


def test_notifier_formats_non_numeric_prices_as_na():
    event = dict(EVENT, current_price="not-a-price", previous_price=float("nan"))
    payload = build_slack_payload(event)
    assert "n/a" in payload["blocks"][2]["fields"][2]["text"]
    assert "n/a" in payload["blocks"][2]["fields"][3]["text"]
