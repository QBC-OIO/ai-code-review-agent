from app import knowledge, learning, store


def test_finished_run_creates_one_editable_unverified_case(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "PG_HOST", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "runs.sqlite3")
    monkeypatch.setattr(knowledge, "DATA_PATH", tmp_path / "error_cases.json")
    monkeypatch.setattr(knowledge, "PG_HOST", "")

    class NoopThread:
        def __init__(self, *, target, args, daemon):
            pass

        def start(self):
            pass

    monkeypatch.setattr(learning.threading, "Thread", NoopThread)
    initial_count = len(knowledge.list_cases())
    run = learning.finish_run({"task_id": "demo", "mode": "model", "state": "passed",
                               "issue": "空输入时应返回空列表", "before": {"output": "FAILED test_empty: AssertionError"},
                               "after": {"output": "1 passed"},
                               "classification": {"label": "目标测试通过", "detail": "修复前失败、修复后通过"}})
    case = next(item for item in knowledge.list_cases() if item["id"] == run["knowledge_case_id"])
    assert len(knowledge.list_cases()) == initial_count + 1
    assert case["auto_generated"] and not case["verified"]
    assert "AssertionError" in case["error_pattern"]
    learning.finish_run(run)
    assert len(knowledge.list_cases()) == initial_count + 1
