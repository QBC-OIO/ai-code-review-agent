import os
import sys
import threading
import time

from app import benchmark, store
from app.model import settings


def test_same_benchmark_task_reuses_active_run(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "PG_HOST", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "runs.sqlite3")
    monkeypatch.setattr(benchmark, "RUN_DIR", tmp_path / "benchmark_runs")
    monkeypatch.setattr(benchmark, "catalog", lambda: [{"instance_id": "repo__name-1", "repo": "repo/name"}])
    monkeypatch.setattr(benchmark, "agent_ready", lambda: True)
    monkeypatch.setattr(benchmark, "ready", lambda: True)
    started = []

    class FakeThread:
        def __init__(self, *, target, args, daemon):
            started.append((target, args, daemon))

        def start(self):
            pass

    monkeypatch.setattr(benchmark.threading, "Thread", FakeThread)
    first = benchmark.submit_agent("repo__name-1", use_rag=True)
    second = benchmark.submit_agent("repo__name-1", use_rag=False)
    third = benchmark.submit("repo__name-1", "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py")
    assert first["id"] == second["id"] == third["id"]
    assert second["already_running"] and third["already_running"]
    assert len(started) == 1


def test_interrupted_worker_does_not_block_new_submission(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "PG_HOST", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "runs.sqlite3")
    store.save({"task_id": "repo__name-1", "mode": "benchmark_agent", "state": "running",
                "worker_pid": 99999999})
    assert store.active_benchmark_run("repo__name-1") is None
    assert store.list_runs()[0]["classification"]["code"] == "interrupted"


def test_project_model_is_qwen4_max(monkeypatch, tmp_path):
    config = tmp_path / "config_data.py"
    config.write_text("DASHSCOPE_API_KEY = 'test-key'\nchat_model_name = 'older-model'\n", encoding="utf-8")
    monkeypatch.setenv("QWEN_CONFIG_FILE", str(config))
    for key in ("LLM_BASE_URL", "LLM_MODEL", "LLM_API_KEY", "AICODING_QWEN_MODEL"):
        monkeypatch.delenv(key, raising=False)
    assert settings()[1] == "qwen4-max"


def test_cancel_stops_child_and_late_worker_save_cannot_reopen_run(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "PG_HOST", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "runs.sqlite3")
    monkeypatch.setattr(benchmark, "RUN_DIR", tmp_path / "benchmark_runs")
    stopped = []
    monkeypatch.setattr(benchmark, "_stop_process", lambda pid, **kwargs: stopped.append((pid, kwargs)))
    run = store.save({"task_id": "repo__name-1", "mode": "benchmark_agent", "state": "running",
                      "worker_pid": 1, "active_process_pid": 4321})
    cancelled = benchmark.cancel_run(run["id"])
    assert cancelled["state"] == "cancelled"
    assert stopped == [(4321, {"force": True})]
    store.save({**run, "state": "running"})
    assert store.get(run["id"])["state"] == "cancelled"


def test_cancel_interrupts_a_running_child_process(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "PG_HOST", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "runs.sqlite3")
    monkeypatch.setattr(benchmark, "RUN_DIR", tmp_path / "benchmark_runs")
    run = store.save({"task_id": "repo__name-1", "mode": "benchmark_agent", "state": "running",
                      "worker_pid": os.getpid()})
    outcomes = []

    def work():
        try:
            benchmark._run_process(run["id"], [sys.executable, "-c", "import time; time.sleep(30)"], timeout=40)
        except benchmark.RunCancelled:
            outcomes.append("cancelled")

    worker = threading.Thread(target=work)
    worker.start()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not store.get(run["id"]).get("active_process_pid"):
        time.sleep(0.02)
    assert store.get(run["id"]).get("active_process_pid")
    benchmark.cancel_run(run["id"])
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert outcomes == ["cancelled"]
