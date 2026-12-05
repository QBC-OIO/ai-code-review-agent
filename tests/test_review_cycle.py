from app import projects, review, store


ORIGINAL = "def is_nonnegative(value):\n    return value > 0\n"
PATCH_1 = ("diff --git a/src/flag.py b/src/flag.py\n--- a/src/flag.py\n+++ b/src/flag.py\n"
           "@@ -1,2 +1,2 @@\n def is_nonnegative(value):\n-    return value > 0\n+    return value >= 0\n")
PATCH_2 = ("diff --git a/src/flag.py b/src/flag.py\n--- a/src/flag.py\n+++ b/src/flag.py\n"
           "@@ -1,2 +1,2 @@\n def is_nonnegative(value):\n-    return value > 0\n"
           "+    return isinstance(value, int) and value >= 0\n")


def test_review_developer_response_and_second_review(monkeypatch, tmp_path):
    monkeypatch.setattr(projects, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(review, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(review, "docker_ready", lambda: False)
    monkeypatch.setattr(store, "PG_HOST", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "runs.sqlite3")
    project = projects.save_project({"src/flag.py": ORIGINAL}, "review-smoke")
    checked = projects.evaluate_project_patch(project["id"], "src/flag.py", PATCH_1)
    origin = store.save({"task_id": project["id"], "project_name": project["name"],
                         "source_path": "src/flag.py", "issue": "Zero should be accepted, non-integers should not crash",
                         "mode": "imported_model", "state": "syntax_ok", "proposal": PATCH_1,
                         "diff": checked["diff"], "before": checked["before"], "after": checked["after"]})
    session = review.start(origin["id"])

    answers = iter([
        {"data": {"summary": "Non-integer inputs are not handled", "findings": [{
            "severity": "medium", "category": "boundary", "line": 2,
            "snippet": "return value >= 0", "scenario": "None raises TypeError",
            "reason": "Comparison assumes an integer", "suggested_test": "Call with None"}]},
         "metrics": {"model": "mock"}},
        {"data": {"responses": [{"id": "R1-1", "decision": "accept",
                               "reason": "The boundary input can raise TypeError"}], "patch": PATCH_2},
         "metrics": {"model": "mock"}},
        {"data": {"summary": "No further actionable finding", "findings": []},
         "metrics": {"model": "mock"}},
    ])
    monkeypatch.setattr(review, "complete_json", lambda *_args, **_kwargs: next(answers))
    first = review.review(session["id"])
    assert first["state"] == "needs_response"
    assert first["rounds"][0]["review"]["findings"][0]["evidence_matched"]
    second = review.respond(session["id"])
    assert second["state"] == "ready_review"
    assert second["candidate"]["syntax"]["passed"]
    assert second["rounds"][0]["responses"][0]["decision"] == "accept"
    final = review.review(session["id"])
    assert final["state"] == "no_findings"
    assert final["rounds"][1]["review"]["findings"] == []
    assert "The boundary input" in review.render_report(session["id"])


def test_reviewer_rejects_action_while_awaiting_response(monkeypatch, tmp_path):
    monkeypatch.setattr(store, "PG_HOST", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "runs.sqlite3")
    session = store.save({"task_id": "demo", "mode": "review_cycle", "state": "needs_response",
                          "rounds": [], "source_path": "src/flag.py"})
    try:
        review.review(session["id"])
    except ValueError as exc:
        assert "当前不允许" in str(exc)
    else:
        assert False, "a second review must be blocked while awaiting response"
