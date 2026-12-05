import json
from pathlib import Path

from app.core import evaluate_patch
from app.evaluation import classify, docker_test
from app.report import render_run, render_summary
from app.tasks import ROOT, TASKS


def test_bundled_reference_repairs_reproduce_then_pass():
    for task in TASKS.values():
        result = evaluate_patch(task, task.solution.read_text(encoding="utf-8"))
        assert result["before"]["exit_code"] != 0
        assert result["after"]["exit_code"] == 0
        assert result["passed"]


def test_failure_classification_distinguishes_unreproduced_and_missing_dependency():
    assert classify({"mode": "model", "state": "failed", "before": {"exit_code": 0},
                     "after": {"exit_code": 1}})["code"] == "baseline_passed"
    assert classify({"mode": "imported_model", "state": "failed",
                     "test_before": {"exit_code": 1},
                     "test_after": {"exit_code": 1, "output": "ModuleNotFoundError: torch"}})["code"] == "dependency"


def test_report_escapes_uploaded_text_and_catalog_has_real_repos():
    html = render_run({"id": "test", "task_id": "<script>alert(1)</script>",
                       "mode": "model", "state": "proposed", "proposal": "<img src=x>"})
    assert "<script>" not in html
    assert "&lt;script&gt;" in html
    assert "&lt;img src=x&gt;" in html
    summary = render_summary([{"id": "x", "task_id": "<script>alert(1)</script>",
                               "mode": "model", "state": "proposed"}])
    assert "<script>" not in summary
    catalog = json.loads((ROOT / "benchmark" / "catalog.json").read_text(encoding="utf-8"))
    assert 10 <= len(catalog) <= 20
    assert len({item["repo"] for item in catalog}) == len(catalog)
    assert all(item["image"].startswith("swebench/sweb.eval.x86_64.") for item in catalog)
    old_error = render_run({"id": "old", "task_id": "astropy", "mode": "benchmark_agent",
                            "state": "failed", "classification": {"code": "agent_error",
                            "label": "Agent 未生成补丁", "detail": "无法下载 x86 评测镜像：EOF"}})
    assert "环境准备失败" in old_error


def test_uploaded_tests_use_no_network_and_read_only_mount(monkeypatch):
    observed = {}

    def fake_run(args, **_kwargs):
        observed["args"] = args
        return type("Result", (), {"returncode": 0, "stdout": "1 passed", "stderr": ""})()

    monkeypatch.setattr("app.evaluation.subprocess.run", fake_run)
    result = docker_test(Path("/tmp/aicoding-smoke"))
    assert result["exit_code"] == 0
    assert ["--network", "none"] == observed["args"][3:5]
    assert "no-new-privileges" in observed["args"]
    assert "type=bind,src=/tmp/aicoding-smoke,dst=/workspace,readonly" in observed["args"]
