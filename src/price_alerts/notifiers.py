"""Notification builders and the offline file outbox.

``build_slack_payload`` and ``build_email_draft`` are pure functions.
``FileNotifier`` writes drafts to a local outbox directory (``.jsonl`` and
``.eml`` files) so nothing leaves the machine.  ``post_webhook`` performs a
real HTTP POST, but only when a caller explicitly passes a URL.
Notifier failures are logged and recorded (``FileNotifier.failures`` +
``failures.jsonl``), never swallowed silently.
"""

from __future__ import annotations

import json
import logging
import math
import re
import uuid
from pathlib import Path
from urllib.parse import urlparse

import requests

logger = logging.getLogger(__name__)


def _fmt_price(value):
    if value is None:
        return "n/a"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "n/a"
    return f"{number:.2f}" if math.isfinite(number) else "n/a"


def build_slack_payload(event, channel=None):
    """Build a Slack incoming-webhook payload dict for one alert event."""
    sku = event.get("sku", "")
    name = event.get("product_name") or sku
    rule = event.get("rule_type", "")
    message = event.get("message") or f"{name} ({sku}) triggered {rule}."
    payload = {
        "text": f"[{rule}] {message}",
        "blocks": [
            {
                "type": "header",
                "text": {"type": "plain_text", "text": f"Price alert: {rule}"},
            },
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": message},
            },
            {
                "type": "section",
                "fields": [
                    {"type": "mrkdwn", "text": f"*SKU:*\n{sku}"},
                    {"type": "mrkdwn", "text": f"*Product:*\n{name}"},
                    {"type": "mrkdwn", "text": f"*Previous price:*\n{_fmt_price(event.get('previous_price'))}"},
                    {"type": "mrkdwn", "text": f"*Current price:*\n{_fmt_price(event.get('current_price'))}"},
                    {"type": "mrkdwn", "text": f"*In stock:*\n{event.get('current_in_stock')}"},
                    {"type": "mrkdwn", "text": f"*Batch:*\n{event.get('batch_id', '')}"},
                ],
            },
        ],
    }
    if channel:
        payload["channel"] = channel
    return payload


def build_email_draft(event, from_address="price-alerts@localhost", to_address=None):
    """Build a complete RFC-822 style ``.eml`` draft string for one event."""
    sku = event.get("sku", "")
    name = event.get("product_name") or sku
    rule = event.get("rule_type", "")
    recipient = to_address or event.get("recipient") or "alerts@example.com"
    sender = event.get("sender") or from_address
    subject = f"[{rule}] {name} ({sku})"
    date = event.get("timestamp") or event.get("created_at") or ""
    lines = [
        f"From: {sender}",
        f"To: {recipient}",
        f"Subject: {subject}",
        f"Date: {date}",
        "MIME-Version: 1.0",
        'Content-Type: text/plain; charset="utf-8"',
        "",
        event.get("message") or subject,
        "",
        f"SKU: {sku}",
        f"Product: {name}",
        f"Rule: {rule}",
        f"Batch: {event.get('batch_id', '')}",
        f"Previous price: {_fmt_price(event.get('previous_price'))}",
        f"Current price: {_fmt_price(event.get('current_price'))}",
        f"Previous in stock: {event.get('previous_in_stock')}",
        f"Current in stock: {event.get('current_in_stock')}",
        f"Timestamp: {date}",
    ]
    return "\n".join(lines) + "\n"


def build_email_payload(event, to_address=None):
    """Structured email payload (headers + body) for SMTP/Gmail integrations."""
    text = build_email_draft(event, to_address=to_address)
    head, _, body = text.partition("\n\n")
    headers = {}
    for line in head.splitlines():
        if ": " in line:
            key, value = line.split(": ", 1)
            headers[key] = value
    return {"headers": headers, "subject": headers.get("Subject", ""), "body": body, "text": text}


def _safe_slug(text):
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(text)).strip("-")
    return slug or "alert"


class FileNotifier:
    """Writes alert drafts to a local outbox directory; never uses network."""

    def __init__(self, outbox_dir="outbox"):
        self.outbox_dir = Path(outbox_dir)
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        self.failures = []

    def notify(self, event):
        """Write one event as JSONL + .eml files; return the paths written."""
        self.outbox_dir.mkdir(parents=True, exist_ok=True)
        stamp = _safe_slug(event.get("timestamp") or event.get("created_at") or "2026-01-01T00-00-00")
        base = f"{_safe_slug(event.get('sku', 'unknown'))}_{_safe_slug(event.get('rule_type', 'alert'))}_{stamp}_{uuid.uuid4().hex[:8]}"
        eml_path = self.outbox_dir / f"{base}.eml"
        jsonl_path = self.outbox_dir / "notifications.jsonl"
        eml_path.write_text(build_email_draft(event), encoding="utf-8")
        record = dict(event)
        record["slack_payload"] = build_slack_payload(event)
        with jsonl_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")
        return {"eml": str(eml_path), "jsonl": str(jsonl_path)}

    send = notify

    def _record_failure(self, failure, event):
        """Best-effort append to ``failures.jsonl``; never masks the failure."""
        try:
            self.outbox_dir.mkdir(parents=True, exist_ok=True)
            with (self.outbox_dir / "failures.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps({**failure, "event": event}, default=str) + "\n")
        except Exception:
            logger.exception("FileNotifier could not record failure to failures.jsonl")

    def notify_all(self, events, raise_on_failure=False):
        """Notify every event, recording per-event failures instead of aborting.

        A failed event neither stops the remaining events nor vanishes
        silently: it is logged, appended to ``failures.jsonl`` in the
        outbox, collected in ``self.failures``, and returned as an
        ``{"eml": None, "jsonl": None, "ok": False, "error": ...}`` entry.
        Pass ``raise_on_failure=True`` to raise ``RuntimeError`` after all
        events have been attempted and failures recorded.
        """
        self.failures = []
        results = []
        for event in events or []:
            try:
                results.append(self.notify(event))
            except Exception as exc:  # recorded below, not swallowed silently
                sku = event.get("sku", "") if isinstance(event, dict) else ""
                rule_type = event.get("rule_type", "") if isinstance(event, dict) else ""
                failure = {
                    "eml": None,
                    "jsonl": None,
                    "ok": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "sku": sku,
                    "rule_type": rule_type,
                }
                self.failures.append(failure)
                results.append(failure)
                logger.exception(
                    "FileNotifier failed for sku=%s rule_type=%s", sku, rule_type
                )
                self._record_failure(failure, event)
        if self.failures and raise_on_failure:
            raise RuntimeError(
                f"{len(self.failures)} notification(s) failed; "
                "see failures.jsonl / FileNotifier.failures"
            )
        return results

    send_all = notify_all
    dispatch = notify_all


class SlackNotifier:
    """Builds Slack payloads; posts only if a webhook URL is configured."""

    def __init__(self, webhook_url=None):
        self.webhook_url = webhook_url

    def notify(self, event):
        payload = build_slack_payload(event)
        if self.webhook_url:
            return post_webhook(self.webhook_url, payload)
        return payload


class WebhookNotifier:
    """Posts events to a webhook, but only when a URL was explicitly set."""

    def __init__(self, url=None):
        self.url = url

    def notify(self, event):
        payload = build_slack_payload(event)
        if not self.url:
            return payload
        return post_webhook(self.url, payload)


def post_webhook(url, payload, timeout=10):
    """POST ``payload`` as JSON to ``url``.  Explicit opt-in only.

    Failures are logged (scheme + host + exception type only, so a webhook
    URL containing a token is never written to logs) and then re-raised;
    they are never swallowed silently.
    """
    if not url:
        raise ValueError("post_webhook requires an explicit url")
    try:
        response = requests.post(url, json=payload, timeout=timeout)
    except Exception as exc:
        parsed = urlparse(str(url))
        safe_url = f"{parsed.scheme}://{parsed.hostname or ''}"
        logger.error(
            "post_webhook failed for %s (%s)", safe_url, type(exc).__name__
        )
        raise
    return {"status_code": response.status_code, "ok": response.ok}
