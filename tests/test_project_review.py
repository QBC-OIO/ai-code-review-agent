import pytest

from app import projects, review, store


FLAG = "def ok(value):\n    return value > 0\n"
USE = "from src.flag import ok\n\ndef checked(value):\n    return ok(value)\n"
PATCH_FLAG = ("diff --git a/src/flag.py b/src/flag.py\n--- a/src/flag.py\n+++ b/src/flag.py\n"
              "@@ -1,2 +1,2 @@\n def ok(value):\n-    return value > 0\n+    return value >= 0\n")
PATCH_USE = ("diff --git a/src/use.py b/src/use.py\n--- a/src/use.py\n+++ b/src/use.py\n"
             "@@ -1,4 +1,4 @@\n from src.flag import ok\n \n def checked(value):\n-    return ok(value)\n+    return ok(int(value))\n")


def setup_project(monkeypatch, tmp_path):
    monkeypatch.setattr(projects, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(review, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(review, "docker_ready", lambda: False)
    monkeypatch.setattr(store, "PG_HOST", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "runs.sqlite3")
    monkeypatch.setattr(review, "search_project", lambda *_a, **_kw: {"hits": []})
    return projects.save_project({"src/flag.py": FLAG, "src/use.py": USE,
                                  "README.md": "Simple project"}, "whole-project")


def test_project_snapshot_reviews_every_uploaded_file_and_generates_patch(monkeypatch, tmp_path):
    project = setup_project(monkeypatch, tmp_path)
    session = review.start_project(project["id"], "", "")
    assert session["candidate"]["snapshot"]
    assert "潜在 Bug" in session["issue"]
    seen = []

    def model(_system, user, **_kwargs):
        seen.append(user)
        if "Batch changed paths" in user:
            assert "src/flag.py" in user and "src/use.py" in user and "README.md" in user
            return {"data": {"summary": "Zero is excluded", "reviewed_paths": project["files"],
                             "findings": [{"path": "src/flag.py", "line": 2,
                                           "snippet": "return value > 0", "severity": "medium",
                                           "category": "boundary", "scenario": "Zero is rejected",
                                           "reason": "The requirement includes zero", "suggested_test": "Check zero"}]},
                    "metrics": {"model": "mock"}}
        return {"data": {"responses": [{"id": "R1-1", "decision": "accept", "reason": "Zero belongs"}],
                         "patch": PATCH_FLAG}, "metrics": {"model": "mock"}}

    monkeypatch.setattr(review, "complete_json", model)
    first = review.review_project(session["id"])
    assert first["rounds"][0]["review"]["reviewed_paths"] == project["files"]
    assert first["rounds"][0]["review"]["findings"][0]["evidence_matched"]
    revised = review.respond_project(session["id"])
    assert revised["candidate"]["changed_paths"] == ["src/flag.py"]
    assert revised["candidate"]["syntax"]["checked_files"] == 2
    assert len(seen) == 2


def test_multifile_patch_checks_all_python_files(monkeypatch, tmp_path):
    project = setup_project(monkeypatch, tmp_path)
    session = review.start_project(project["id"], "Check both changes against the requirement",
                                   PATCH_FLAG + PATCH_USE, notes="Also inspect API compatibility")
    assert session["candidate"]["changed_paths"] == ["src/flag.py", "src/use.py"]
    assert session["candidate"]["syntax"]["checked_files"] == 2
    assert session["candidate"]["syntax"]["passed"]
    assert not session["candidate"].get("snapshot")
    assert "潜在 Bug" in session["issue"]
    assert "Check both changes" in session["user_notes"]
    assert "Also inspect API" in session["user_notes"]


def test_project_review_accepts_file_larger_than_legacy_single_file_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(projects, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(review, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(review, "docker_ready", lambda: False)
    monkeypatch.setattr(store, "PG_HOST", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "runs.sqlite3")
    long_file = "# " + "a" * 17000 + "\n" + FLAG
    project = projects.save_project({"src/long.py": long_file}, "large-file")
    session = review.start_project(project["id"], "Review the complete Python project", "")
    sections = review._snapshot_sections(project["id"], project)
    assert len(sections) > 1
    assert session["candidate"]["syntax"]["passed"]


def test_single_round_report_excludes_other_rounds_and_later_patch(monkeypatch, tmp_path):
    project = setup_project(monkeypatch, tmp_path)
    session = review.start_project(project["id"], "", "")
    first_candidate = session["candidate"]
    second_candidate = {**first_candidate, "patch": "SECOND_ROUND_PATCH"}
    session["rounds"] = [
        {"number": 1, "candidate": first_candidate,
         "review": {"summary": "FIRST_ROUND_SUMMARY", "findings": [], "user_notes": "first note"},
         "responses": [{"id": "R1-1", "decision": "reject", "reason": "FIRST_ROUND_REPLY"}],
         "code_changed": False},
        {"number": 2, "candidate": second_candidate,
         "review": {"summary": "SECOND_ROUND_SUMMARY", "findings": [], "user_notes": "second note"}},
    ]
    session["candidate"] = second_candidate
    store.save(session)

    first = review.render_report(session["id"], round_number=1)
    assert "第 1 轮 AI 代码评审报告" in first
    assert "FIRST_ROUND_SUMMARY" in first and "FIRST_ROUND_REPLY" in first
    assert "first note" in first
    assert "SECOND_ROUND_SUMMARY" not in first and "SECOND_ROUND_PATCH" not in first
    assert "second note" not in first
    assert "SECOND_ROUND_SUMMARY" in review.render_report(session["id"])
    with pytest.raises(ValueError, match="评审轮次不存在"):
        review.render_report(session["id"], round_number=3)
