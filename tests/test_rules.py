"""Rule evaluator tests (offline, pure functions)."""

from price_alerts.rules import evaluate_watch


def watch(**overrides):
    base = {
        "sku": "SKU-1", "product_name": "Widget",
        "price_below_threshold": 80, "price_drop_pct": 10, "price_spike_pct": 15,
        "alert_on_stockout": True, "alert_on_back_in_stock": True,
        "alert_on_new_product": True, "cooldown_hours": 24,
    }
    base.update(overrides)
    return base


def snap(price, in_stock=True):
    return {"sku": "SKU-1", "product_name": "Widget", "price": price, "in_stock": in_stock}


def test_price_below_threshold_triggers():
    events = evaluate_watch(watch(), snap(100), snap(69), batch_id="b1", timestamp="2026-02-15T09:00:00")
    below = [e for e in events if e["rule_type"] == "price_below_threshold"]
    assert len(below) == 1
    assert below[0]["current_price"] == 69.0
    assert below[0]["previous_price"] == 100.0
    assert below[0]["sku"] == "SKU-1"


def test_price_below_threshold_not_triggered_above_threshold():
    events = evaluate_watch(watch(), snap(100), snap(90))
    assert [e for e in events if e["rule_type"] == "price_below_threshold"] == []


def test_price_drop_pct_triggers_at_threshold():
    events = evaluate_watch(watch(price_below_threshold=None), snap(100), snap(90))
    drops = [e for e in events if e["rule_type"] == "price_drop_pct"]
    assert len(drops) == 1
    assert "10.00%" in drops[0]["message"]


def test_price_drop_pct_not_triggered_for_small_drop():
    events = evaluate_watch(watch(), snap(100), snap(96))
    assert [e for e in events if e["rule_type"] == "price_drop_pct"] == []


def test_price_spike_pct_triggers():
    events = evaluate_watch(watch(), snap(100), snap(120))
    spikes = [e for e in events if e["rule_type"] == "price_spike_pct"]
    assert len(spikes) == 1
    assert "20.00%" in spikes[0]["message"]


def test_stockout_on_in_to_out():
    events = evaluate_watch(watch(), snap(100, True), snap(100, False))
    assert [e["rule_type"] for e in events if e["rule_type"] == "stockout"] == ["stockout"]


def test_back_in_stock_on_out_to_in():
    events = evaluate_watch(watch(), snap(100, False), snap(100, True))
    assert [e["rule_type"] for e in events if e["rule_type"] == "back_in_stock"] == ["back_in_stock"]


def test_new_product_when_no_previous_snapshot():
    events = evaluate_watch(watch(price_below_threshold=None), None, snap(100))
    assert [e["rule_type"] for e in events] == ["new_product"]


def test_no_events_when_nothing_changed():
    events = evaluate_watch(watch(), snap(100, True), snap(100, True))
    assert events == []
