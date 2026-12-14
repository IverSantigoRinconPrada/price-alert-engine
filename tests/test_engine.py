"""Engine tests: batches, idempotency and cooldown suppression."""

from price_alerts.engine import AlertEngine


def make_engine(tmp_path):
    engine = AlertEngine(tmp_path / "alerts.db")
    engine.upsert_watch({
        "sku": "AUR-100", "product_name": "Aurora Wireless Headphones",
        "price_below_threshold": 80, "price_drop_pct": 10, "price_spike_pct": 15,
        "alert_on_stockout": True, "alert_on_back_in_stock": True,
        "alert_on_new_product": False, "cooldown_hours": 24,
    })
    return engine


def snap(price, in_stock=True):
    return {"sku": "AUR-100", "product_name": "Aurora Wireless Headphones",
            "price": price, "in_stock": in_stock}


def test_evaluate_second_batch_generates_expected_alerts(tmp_path):
    engine = make_engine(tmp_path)
    first = engine.evaluate_batch("2026-02-14", [snap(99)], now="2026-02-14T09:00:00")
    assert first["alerts_generated"] == 0
    second = engine.evaluate_batch("2026-02-15", [snap(69)], now="2026-02-15T09:00:00")
    assert second["alerts_generated"] == 2
    assert second["by_type"] == {"price_below_threshold": 1, "price_drop_pct": 1}
    assert len(engine.get_alerts()) == 2
    engine.close()


def test_batch_idempotency_rerun_is_noop(tmp_path):
    engine = make_engine(tmp_path)
    engine.evaluate_batch("2026-02-14", [snap(99)], now="2026-02-14T09:00:00")
    engine.evaluate_batch("2026-02-15", [snap(69)], now="2026-02-15T09:00:00")
    again = engine.evaluate_batch("2026-02-15", [snap(69)], now="2026-02-15T10:00:00")
    assert again["idempotent"] is True
    assert again["alerts_generated"] == 0
    assert len(engine.get_alerts()) == 2
    assert len(engine.get_snapshots()) == 2
    engine.close()


def test_cooldown_suppresses_repeat_alert_within_window(tmp_path):
    engine = make_engine(tmp_path)
    engine.evaluate_batch("2026-02-14", [snap(99)], now="2026-02-14T09:00:00")
    engine.evaluate_batch("2026-02-15", [snap(69)], now="2026-02-15T09:00:00")
    # 68 vs 69 is <10% drop and stays below threshold: only below-threshold
    # candidate exists, and it is inside the 24h cooldown.
    third = engine.evaluate_batch("2026-02-15-10h", [snap(68)], now="2026-02-15T10:00:00")
    assert third["alerts_generated"] == 0
    assert third["suppressed_cooldown"] == 1
    assert len(engine.get_alerts()) == 2
    engine.close()


def test_cooldown_expires_after_window(tmp_path):
    engine = make_engine(tmp_path)
    engine.evaluate_batch("2026-02-14", [snap(99)], now="2026-02-14T09:00:00")
    engine.evaluate_batch("2026-02-15", [snap(69)], now="2026-02-15T09:00:00")
    later = engine.evaluate_batch("2026-02-16-10h", [snap(68)], now="2026-02-16T10:00:00")
    assert later["alerts_generated"] == 1
    assert later["by_type"] == {"price_below_threshold": 1}
    assert len(engine.get_alerts()) == 3
    engine.close()


def test_engine_stores_watches_snapshots_and_deterministic_timestamps(tmp_path):
    engine = make_engine(tmp_path)
    engine.evaluate_batch("2026-02-14", [snap(99)], now="2026-02-14T09:00:00")
    engine.evaluate_batch("2026-02-15", [snap(69)], now="2026-02-15T09:00:00")
    assert [w["sku"] for w in engine.get_watches()] == ["AUR-100"]
    assert len(engine.get_snapshots()) == 2
    alerts = engine.get_alerts()
    assert {a["created_at"] for a in alerts} == {"2026-02-15T09:00:00"}
    assert {a["batch_id"] for a in alerts} == {"2026-02-15"}
    engine.close()


def test_stockout_and_back_in_stock_through_engine(tmp_path):
    engine = make_engine(tmp_path)
    engine.evaluate_batch("b1", [snap(99, True)], now="2026-02-14T09:00:00")
    out = engine.evaluate_batch("b2", [snap(99, False)], now="2026-02-15T09:00:00")
    assert out["by_type"] == {"stockout": 1}
    back = engine.evaluate_batch("b3", [snap(99, True)], now="2026-02-16T09:00:00")
    assert back["by_type"] == {"back_in_stock": 1}
    engine.close()
