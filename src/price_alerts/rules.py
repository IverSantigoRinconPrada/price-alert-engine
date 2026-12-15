"""Pure alert rule evaluators.

Each evaluator receives a watch config dict plus the previous and current
product snapshots (either may carry ``sku``, ``product_name``, ``price`` and
``in_stock``) and returns a list of ``AlertEvent`` dicts.  Evaluators have no
side effects and do no I/O, so they are trivial to test in isolation.

Watch config keys (aliases in parentheses are also accepted)::

    sku                          product identifier (required)
    product_name                 display name (name)
    price_below_threshold        price threshold (price_below, below)
    price_drop_pct               drop % threshold (drop_pct, drop_pct_threshold)
    price_spike_pct              spike % threshold (spike_pct, spike_pct_threshold)
    alert_on_stockout            bool, default True
    alert_on_back_in_stock       bool, default True
    alert_on_new_product         bool, default False
    cooldown_hours               handled by the engine, ignored here

Edge semantics (no crashes on dirty snapshot data):

* Missing, non-numeric, NaN or infinite prices are treated as missing
  (``None``); numeric rules that need the value are then skipped.
* Percentage-change rules need a positive previous price.  A previous
  price of zero or less yields no percentage change, so a spike/drop
  never fires off a zero/negative baseline (no division by zero).
  A negative *current* price is stored as-is and can fire
  ``price_below_threshold`` (and a drop vs a positive previous price).
* Missing/``None``/empty ``in_stock`` is treated as out-of-stock
  (``False``), matching the engine's storage of snapshots.
"""

from __future__ import annotations

import math


def _get(mapping, *keys, default=None):
    for key in keys:
        if key in mapping and mapping[key] is not None and mapping[key] != "":
            return mapping[key]
    return default


def parse_bool(value, default=False):
    """Normalise the many shapes a boolean flag arrives in (CSV, JSON, ...)."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, float) and not math.isfinite(value):
        return default
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in ("true", "t", "yes", "y", "1", "in", "in_stock", "active"):
        return True
    if text in ("false", "f", "no", "n", "0", "out", "out_of_stock", "inactive"):
        return False
    return default


def _to_float(value):
    # Missing/non-numeric/non-finite prices become None (rule skipped);
    # this coercion is intentional and documented, not a swallowed error.
    if value is None or value == "":
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _pct_change(previous, current):
    # A zero/negative baseline has no meaningful percentage change.
    if previous is None or current is None or previous <= 0:
        return None
    return (current - previous) / previous * 100.0


def _make_event(watch, previous, current, rule_type, message, batch_id="", timestamp=""):
    curr = current or {}
    prev = previous or {}
    return {
        "sku": _get(curr, "sku", default=_get(watch, "sku", default=_get(prev, "sku", default=""))),
        "product_name": _get(
            curr, "product_name", "name",
            default=_get(watch, "product_name", "name",
                         default=_get(prev, "product_name", "name", default="")),
        ),
        "rule_type": rule_type,
        "message": message,
        "batch_id": batch_id,
        "timestamp": timestamp,
        "previous_price": _to_float(_get(prev, "price")),
        "current_price": _to_float(_get(curr, "price")),
        "previous_in_stock": (
            parse_bool(prev.get("in_stock"), default=False) if prev else None
        ),
        "current_in_stock": (
            parse_bool(curr.get("in_stock"), default=False) if curr else None
        ),
        "threshold": _to_float(
            _get(watch, "price_below_threshold", "price_below", "below",
                 "price_drop_pct", "drop_pct", "drop_pct_threshold",
                 "price_spike_pct", "spike_pct", "spike_pct_threshold")
        ),
    }


def check_price_below_threshold(watch, previous, current, batch_id="", timestamp=""):
    """Alert when the current price is strictly below the watch threshold."""
    if current is None:
        return []
    threshold = _to_float(_get(watch, "price_below_threshold", "price_below", "below"))
    price = _to_float(current.get("price"))
    if threshold is None or price is None or price >= threshold:
        return []
    name = _get(current, "product_name", "name", default=_get(watch, "product_name", "name", default=watch.get("sku", "")))
    return [_make_event(
        watch, previous, current, "price_below_threshold",
        f"{name} ({watch.get('sku', '')}) is priced at {price:.2f}, below the {threshold:.2f} threshold.",
        batch_id=batch_id, timestamp=timestamp,
    )]


def check_price_drop_pct(watch, previous, current, batch_id="", timestamp=""):
    """Alert when the price fell by at least ``price_drop_pct`` percent."""
    if previous is None or current is None:
        return []
    threshold = _to_float(_get(watch, "price_drop_pct", "drop_pct", "drop_pct_threshold"))
    prev_price = _to_float(previous.get("price"))
    curr_price = _to_float(current.get("price"))
    change = _pct_change(prev_price, curr_price)
    if threshold is None or change is None or change > -threshold:
        return []
    name = _get(current, "product_name", "name", default=_get(watch, "product_name", "name", default=watch.get("sku", "")))
    return [_make_event(
        watch, previous, current, "price_drop_pct",
        f"{name} ({watch.get('sku', '')}) dropped {abs(change):.2f}% from {prev_price:.2f} to {curr_price:.2f}.",
        batch_id=batch_id, timestamp=timestamp,
    )]


def check_price_spike_pct(watch, previous, current, batch_id="", timestamp=""):
    """Alert when the price rose by at least ``price_spike_pct`` percent."""
    if previous is None or current is None:
        return []
    threshold = _to_float(_get(watch, "price_spike_pct", "spike_pct", "spike_pct_threshold"))
    prev_price = _to_float(previous.get("price"))
    curr_price = _to_float(current.get("price"))
    change = _pct_change(prev_price, curr_price)
    if threshold is None or change is None or change < threshold:
        return []
    name = _get(current, "product_name", "name", default=_get(watch, "product_name", "name", default=watch.get("sku", "")))
    return [_make_event(
        watch, previous, current, "price_spike_pct",
        f"{name} ({watch.get('sku', '')}) spiked {change:.2f}% from {prev_price:.2f} to {curr_price:.2f}.",
        batch_id=batch_id, timestamp=timestamp,
    )]


def check_stockout(watch, previous, current, batch_id="", timestamp=""):
    """Alert on an in-stock -> out-of-stock transition."""
    if previous is None or current is None:
        return []
    if not parse_bool(_get(watch, "alert_on_stockout", "stockout", default=True), default=True):
        return []
    was_in = parse_bool(previous.get("in_stock"), default=False)
    is_in = parse_bool(current.get("in_stock"), default=False)
    if not (was_in and not is_in):
        return []
    name = _get(current, "product_name", "name", default=_get(watch, "product_name", "name", default=watch.get("sku", "")))
    return [_make_event(
        watch, previous, current, "stockout",
        f"{name} ({watch.get('sku', '')}) just went out of stock.",
        batch_id=batch_id, timestamp=timestamp,
    )]


def check_back_in_stock(watch, previous, current, batch_id="", timestamp=""):
    """Alert on an out-of-stock -> in-stock transition."""
    if previous is None or current is None:
        return []
    if not parse_bool(_get(watch, "alert_on_back_in_stock", "back_in_stock", default=True), default=True):
        return []
    was_in = parse_bool(previous.get("in_stock"), default=False)
    is_in = parse_bool(current.get("in_stock"), default=False)
    if not (not was_in and is_in):
        return []
    name = _get(current, "product_name", "name", default=_get(watch, "product_name", "name", default=watch.get("sku", "")))
    return [_make_event(
        watch, previous, current, "back_in_stock",
        f"{name} ({watch.get('sku', '')}) is back in stock.",
        batch_id=batch_id, timestamp=timestamp,
    )]


def check_new_product(watch, previous, current, batch_id="", timestamp=""):
    """Alert when a watched SKU appears for the first time."""
    if current is None or previous is not None:
        return []
    if not parse_bool(_get(watch, "alert_on_new_product", "new_product", default=False), default=False):
        return []
    name = _get(current, "product_name", "name", default=_get(watch, "product_name", "name", default=watch.get("sku", "")))
    return [_make_event(
        watch, previous, current, "new_product",
        f"{name} ({watch.get('sku', '')}) is a newly tracked product.",
        batch_id=batch_id, timestamp=timestamp,
    )]


RULE_CHECKS = (
    check_price_below_threshold,
    check_price_drop_pct,
    check_price_spike_pct,
    check_stockout,
    check_back_in_stock,
    check_new_product,
)


def evaluate_watch(watch, previous, current, batch_id="", timestamp=""):
    """Run every rule for one watch; return all AlertEvent dicts produced."""
    events = []
    for check in RULE_CHECKS:
        events.extend(check(watch, previous, current, batch_id=batch_id, timestamp=timestamp))
    return events


# Backwards-friendly aliases.
evaluate_rules = evaluate_watch
evaluate_all_rules = evaluate_watch
