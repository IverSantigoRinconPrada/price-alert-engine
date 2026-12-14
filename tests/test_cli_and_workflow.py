"""CLI, sample-data and n8n workflow tests."""

import csv
import json
import sys
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "examples"))

from price_alerts.cli import main  # noqa: E402
import generate_sample_data  # noqa: E402


def test_generate_sample_data_writes_both_2026_batches(tmp_path):
    paths = generate_sample_data.generate(tmp_path / "data")
    with open(paths["snapshots"], newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert {r["batch_id"] for r in rows} == {"2026-02-14", "2026-02-15"}
    assert len(rows) == 7
    with open(paths["watches"], newline="", encoding="utf-8") as handle:
        watches = list(csv.DictReader(handle))
    assert [w["sku"] for w in watches] == ["AUR-100", "KB-200", "HUB-300", "LAMP-400"]


def test_cli_evaluate_and_report_from_csvs(tmp_path):
    data = generate_sample_data.generate(tmp_path / "data")
    db = tmp_path / "alerts.db"
    outbox = tmp_path / "outbox"
    assert main([
        "evaluate", "--watches", data["watches"], "--snapshots", data["snapshots"],
        "--batch-id", "2026-02-14", "--db", str(db), "--outbox", str(outbox),
    ]) == 0
    assert main([
        "evaluate", "--watches", data["watches"], "--snapshots", data["snapshots"],
        "--batch-id", "2026-02-15", "--db", str(db), "--outbox", str(outbox),
    ]) == 0
    report = tmp_path / "alerts.xlsx"
    assert main(["report", "--db", str(db), "--output", str(report)]) == 0
    workbook = load_workbook(report)
    assert workbook.sheetnames == ["Alerts_Log", "Watches", "Summary"]
    alert_rows = list(workbook["Alerts_Log"].iter_rows(values_only=True))
    # Header + 6 alerts (drop, below x2, back-in-stock, stockout, new product).
    assert len(alert_rows) == 7
    rule_types = sorted(r[3] for r in alert_rows[1:])
    assert rule_types == [
        "back_in_stock", "new_product", "price_below_threshold",
        "price_below_threshold", "price_drop_pct", "stockout",
    ]
    assert (outbox / "notifications.jsonl").exists()


def test_cli_demo_creates_outputs_with_expected_counts(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["demo"]) == 0
    assert (tmp_path / "alerts.db").exists()
    assert (tmp_path / "alerts.xlsx").exists()
    lines = (tmp_path / "outbox" / "notifications.jsonl").read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 6
    by_type = {}
    for line in lines:
        record = json.loads(line)
        by_type[record["rule_type"]] = by_type.get(record["rule_type"], 0) + 1
    assert by_type == {
        "price_below_threshold": 2,
        "price_drop_pct": 1,
        "back_in_stock": 1,
        "stockout": 1,
        "new_product": 1,
    }


def test_n8n_workflow_is_valid_and_connections_resolve():
    path = ROOT / "workflows" / "n8n_price_alert_dispatcher.json"
    workflow = json.loads(path.read_text(encoding="utf-8"))
    node_names = {node["name"] for node in workflow["nodes"]}
    assert node_names == {
        "Schedule Trigger", "Evaluate Batch via Local Bridge",
        "Has Alerts?", "Slack Alert", "Gmail Alert",
    }
    types = {node["name"]: node["type"] for node in workflow["nodes"]}
    assert types["Schedule Trigger"] == "n8n-nodes-base.scheduleTrigger"
    assert types["Evaluate Batch via Local Bridge"] == "n8n-nodes-base.httpRequest"
    assert types["Has Alerts?"] == "n8n-nodes-base.if"
    assert types["Slack Alert"] == "n8n-nodes-base.slack"
    assert types["Gmail Alert"] == "n8n-nodes-base.gmail"
    for source, output in workflow["connections"].items():
        assert source in node_names
        for branch in output["main"]:
            for target in branch:
                assert target["node"] in node_names
    assert workflow["connections"]["Schedule Trigger"]["main"][0][0]["node"] == "Evaluate Batch via Local Bridge"
    assert workflow["connections"]["Has Alerts?"]["main"][0][0]["node"] == "Slack Alert"


def test_readme_and_project_metadata_are_present():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "price-alert-engine" in readme
    assert "price_drop_pct" in readme
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert 'license = "MIT"' in pyproject
    for forbidden in ("License :: OS Independent", "classifier"):
        assert forbidden not in pyproject
