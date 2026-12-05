import base64
import io
import zipfile

import pytest

from app import projects, review, store


ORIGINAL = "def accepts_zero(value):\n    return value > 0\n"
UPDATED = "def accepts_zero(value):\n    return value >= 0\n"
FINDING = {"id": "R1-1", "path": "src/flag.py", "line": 2,
           "severity": "medium", "category": "boundary", "snippet": "return value > 0",
           "scenario": "Zero is rejected", "reason": "Boundary not covered",
           "suggested_test": "Check zero", "evidence_matched": True}


def waiting_session(monkeypatch, tmp_path):
    monkeypatch.setattr(projects, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(review, "PROJECTS", tmp_path / "projects")
    monkeypatch.setattr(review, "docker_ready", lambda: False)
    monkeypatch.setattr(store, "PG_HOST", "")
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "runs.sqlite3")
    project = projects.save_project({"src/flag.py": ORIGINAL, "README.md": "Example\n"}, "local-dev")
    session = review.start_project(project["id"], "", "")
    session["rounds"] = [{"number": 1, "review": {"summary": "Boundary risk",
                                              "findings": [FINDING], "reviewed_paths": project["files"]},
                          "candidate": session["candidate"], "responses": None}]
    session["state"] = "needs_response"
    return project, store.save(session)


def test_external_rebuttal_document_advances_without_fabricating_a_patch(monkeypatch, tmp_path):
    _, session = waiting_session(monkeypatch, tmp_path)
    result = review.submit_external_project_response(session["id"], document_name="reply.md",
                                                      document_text="R1-1：反驳：此函数只用于正整数。")
    assert result["state"] == "ready_review"
    assert result["candidate"]["patch"] == ""
    assert result["rounds"][0]["responses"][0]["decision"] == "reject"
    assert "外部开发 AI 上传" in review.render_report(session["id"])


def test_external_code_without_document_is_marked_unanswered(monkeypatch, tmp_path):
    _, session = waiting_session(monkeypatch, tmp_path)
    result = review.submit_external_project_response(session["id"],
        files=[{"path": "flag.py", "content": UPDATED}])
    assert result["state"] == "ready_review"
    assert result["candidate"]["syntax"]["passed"]
    assert result["candidate"]["changed_paths"] == ["src/flag.py"]
    assert result["rounds"][0]["responses"][0]["decision"] == "unanswered"


def test_external_acceptance_and_modified_project_zip(monkeypatch, tmp_path):
    _, session = waiting_session(monkeypatch, tmp_path)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("edited-project/src/flag.py", UPDATED)
    result = review.submit_external_project_response(session["id"],
        document_name="reply.json",
        document_text='{"responses":[{"id":"R1-1","decision":"accept","reason":"Zero is valid"}]}',
        zip_base64=base64.b64encode(buffer.getvalue()).decode())
    assert result["rounds"][0]["responses"][0]["decision"] == "accept"
    assert "return value >= 0" in result["candidate"]["patch"]
    assert projects.read_file(session["task_id"], "src/flag.py") == ORIGINAL


def test_accepted_document_advances_without_code_and_preserves_original_project(monkeypatch, tmp_path):
    _, session = waiting_session(monkeypatch, tmp_path)
    result = review.submit_external_project_response(session["id"], document_name="reply.md",
                                                     document_text="R1-1：接受：确实遗漏零。")
    assert result["state"] == "ready_review"
    assert result["rounds"][0]["responses"][0]["decision"] == "accept"
    assert result["rounds"][0]["code_changed"] is False
    assert result["candidate"]["patch"] == ""
    assert projects.read_file(session["task_id"], "src/flag.py") == ORIGINAL
    assert "候选代码未改变" in review.render_report(session["id"])


def test_next_review_uses_document_replies_and_optional_notes(monkeypatch, tmp_path):
    project, session = waiting_session(monkeypatch, tmp_path)
    review.submit_external_project_response(session["id"], document_name="reply.md",
                                            document_text="R1-1：反驳：本函数只处理正整数。")
    monkeypatch.setattr(review, "search_project", lambda *_a, **_kw: {"hits": []})
    seen = []

    def model(system, user, **_kwargs):
        seen.append((system, user))
        return {"data": {"summary": "Reviewed rebuttal", "reviewed_paths": project["files"],
                         "findings": []}, "metrics": {"model": "mock"}}

    monkeypatch.setattr(review, "complete_json", model)
    second = review.review_project(session["id"], notes="额外检查零值处理，但保留全部默认检查目标")
    assert second["state"] == "no_findings"
    assert second["rounds"][1]["review"]["user_notes"].startswith("额外检查零值")
    assert "潜在 Bug" in seen[0][1]
    assert "本函数只处理正整数" in seen[0][1]
    assert "Previous response included code changes: False" in seen[0][1]


def test_older_staged_document_can_continue_directly(monkeypatch, tmp_path):
    project, session = waiting_session(monkeypatch, tmp_path)
    session["rounds"][0]["external_draft"] = {
        "responses": [{"id": "R1-1", "decision": "accept", "reason": "Zero should be allowed"}],
        "document_name": "older.md", "document": "R1-1：接受：零应该有效。"}
    store.save(session)
    monkeypatch.setattr(review, "search_project", lambda *_a, **_kw: {"hits": []})
    monkeypatch.setattr(review, "complete_json", lambda *_a, **_kw: {
        "data": {"summary": "Retested", "reviewed_paths": project["files"], "findings": []},
        "metrics": {"model": "mock"}})
    result = review.review_project(session["id"])
    assert result["state"] == "no_findings"
    assert result["rounds"][0]["responses"][0]["decision"] == "accept"
    assert result["rounds"][0]["code_changed"] is False


def test_word_rebuttal_document_is_read_without_calling_a_model(monkeypatch, tmp_path):
    _, session = waiting_session(monkeypatch, tmp_path)
    xml = ('<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
           '<w:body><w:p><w:r><w:t>R1-1：反驳：此检查不处理零。</w:t></w:r></w:p></w:body></w:document>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("word/document.xml", xml)
    result = review.submit_external_project_response(session["id"],
        document_name="reply.docx", document_base64=base64.b64encode(buffer.getvalue()).decode())
    assert result["rounds"][0]["responses"][0]["decision"] == "reject"


def test_stale_round_ids_are_rejected_without_changing_session(monkeypatch, tmp_path):
    _, session = waiting_session(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="不属于当前轮次"):
        review.submit_external_project_response(session["id"], document_name="old.md",
                                                  document_text="R2-1：反驳：旧轮次意见。")
    assert store.get(session["id"])["state"] == "needs_response"
