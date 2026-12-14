"""Notifier tests: payload builders + file outbox (no real network)."""

import json

import price_alerts.notifiers as notifiers
from price_alerts.notifiers import (
    FileNotifier,
    build_email_draft,
    build_slack_payload,
    post_webhook,
)

EVENT = {
    "sku": "AUR-100",
    "product_name": "Aurora Wireless Headphones",
    "rule_type": "price_drop_pct",
    "message": "Aurora Wireless Headphones (AUR-100) dropped 30.30% from 99.00 to 69.00.",
    "batch_id": "2026-02-15",
    "timestamp": "2026-02-15T09:00:00",
    "previous_price": 99.0,
    "current_price": 69.0,
    "previous_in_stock": True,
    "current_in_stock": True,
    "threshold": 10.0,
}


def test_build_slack_payload_structure():
    payload = build_slack_payload(EVENT)
    assert payload["text"].startswith("[price_drop_pct]")
    assert "AUR-100" in payload["text"]
    fields = payload["blocks"][2]["fields"]
    assert any("AUR-100" in f["text"] for f in fields)
    assert any("69.00" in f["text"] for f in fields)


def test_build_email_draft_contains_headers_and_body():
    draft = build_email_draft(EVENT)
    assert draft.startswith("From: ")
    assert "\nTo: alerts@example.com\n" in draft
    assert "Subject: [price_drop_pct] Aurora Wireless Headphones (AUR-100)" in draft
    assert "Date: 2026-02-15T09:00:00" in draft
    assert "\n\n" in draft
    assert "dropped 30.30%" in draft


def test_file_notifier_writes_jsonl_and_eml(tmp_path):
    notifier = FileNotifier(tmp_path / "outbox")
    results = notifier.notify_all([EVENT])
    assert len(results) == 1
    eml = next((tmp_path / "outbox").glob("*.eml"))
    assert "Subject: [price_drop_pct]" in eml.read_text(encoding="utf-8")
    lines = (tmp_path / "outbox" / "notifications.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["sku"] == "AUR-100"
    assert record["slack_payload"]["blocks"][0]["text"]["text"] == "Price alert: price_drop_pct"


def test_post_webhook_uses_mocked_requests_only_when_called(monkeypatch):
    calls = []

    class FakeResponse:
        status_code = 204
        ok = True

    def fake_post(url, json=None, timeout=None):
        calls.append((url, json, timeout))
        return FakeResponse()

    monkeypatch.setattr(notifiers.requests, "post", fake_post)
    # Building payloads must not touch the network.
    build_slack_payload(EVENT)
    build_email_draft(EVENT)
    assert calls == []
    result = post_webhook("https://hooks.example.invalid/services/TEST", {"text": "hi"})
    assert result == {"status_code": 204, "ok": True}
    assert len(calls) == 1
    assert calls[0][0].startswith("https://hooks.example.invalid/")


def test_post_webhook_requires_explicit_url():
    try:
        post_webhook("", {"text": "hi"})
    except ValueError as exc:
        assert "explicit url" in str(exc)
    else:
        raise AssertionError("expected ValueError for empty url")
