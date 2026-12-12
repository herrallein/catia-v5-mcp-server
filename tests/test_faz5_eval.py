"""Offline tests for the agent evaluation runner (no CATIA, no claude CLI)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals"))

import run_eval  # noqa: E402


def test_tasks_are_well_formed():
    tasks = run_eval.load_tasks()
    assert len(tasks) == 18 and len({t["id"] for t in tasks}) == 18
    for task in tasks:
        assert task["mode"] in ("write", "read") and task["prompt"]
        assert task["checks"], task["id"]
        assert ("setup" in task) == (task["mode"] == "read"), task["id"]


def test_numbers_in_reads_common_formats():
    values = run_eval.numbers_in("Volume 14,463.01 mm3 (1.449,7 mm2); holes at (90, 50), 6 mm")
    for want in (14463.01, 1449.7, 90, 50, 6):
        assert any(abs(v - want) < 1e-6 for v in values), want


def test_answer_ok_reports_missing_values():
    assert run_eval.answer_ok("about 9424.78 mm3", [[9424.778, 0.002]]) == []
    assert run_eval.answer_ok("9000 mm3", [[9424.778, 0.002]]) == ["answer lacks 9424.78"]


def test_summarize_stream_counts_calls_errors_and_result():
    lines = [
        json.dumps({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "name": "mcp__catia__catia_new_part"},
            {"type": "text", "text": "x"}]}}),
        json.dumps({"type": "user", "message": {"content": [
            {"type": "tool_result", "is_error": True}]}}),
        "not json",
        json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 3,
                    "total_cost_usd": 0.12, "result": "Volume 8000 mm3"}),
    ]
    stats = run_eval.summarize_stream(lines)
    assert stats["tool_calls"] == 1 and stats["tool_errors"] == 1
    assert stats["tools"] == ["catia_new_part"] and stats["turns"] == 3
    assert stats["answer"] == "Volume 8000 mm3" and stats["agent_error"] is None
    timeout = run_eval.summarize_stream([json.dumps(
        {"type": "result", "subtype": "timeout", "is_error": True})])
    assert timeout["agent_error"] == "timeout"


def test_agent_config_protects_writes_and_reads_read_only(tmp_path):
    for mode, flag in (("write", "--protect-open-documents"), ("read", "--read-only")):
        path = tmp_path / f"{mode}.json"
        run_eval.agent_config(path, tmp_path, mode)
        server = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]["catia"]
        assert server["args"][-1] == flag and server["env"]["PYTHONPATH"] == str(tmp_path)


def test_report_summary(tmp_path):
    rows = [
        {"label": "x", "id": "a", "mode": "write", "success": True, "tool_calls": 10,
         "tool_errors": 1, "cost_usd": 0.5, "duration_s": 60},
        {"label": "x", "id": "b", "mode": "read", "success": False, "problems": "setup"},
    ]
    summary = run_eval.write_report(rows, tmp_path, "x")
    assert summary["passed"] == 1 and summary["tasks"] == 2
    assert summary["mean_tool_calls"] == 10 and summary["minutes"] == 1.0
    assert (tmp_path / "results_x.csv").read_text(encoding="utf-8").startswith("label,model,attempt,id")


def test_numbers_in_reads_space_thousands_and_unicode_minus():
    values = run_eval.numbers_in("Volume 14 463,01 mm3, offset −5")
    assert 14463.01 in values and -5 in values
