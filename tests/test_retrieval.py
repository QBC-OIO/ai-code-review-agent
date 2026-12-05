from app.retrieval import _lexical_rank, chunks_for_file, context_from_hits, search_project
from app.projects import save_project


def test_code_retrieval_prefers_relevant_function_and_preserves_lines():
    source = "def should_retry(status):\n    return status >= 400\n\ndef paginate(page):\n    return page * 10\n"
    chunks = chunks_for_file("src/policy.py", source)
    assert len(chunks) == 2
    ranked = _lexical_rank(chunks, "retry status code 429")
    assert chunks[ranked[0][0]]["symbol"] == "should_retry"
    assert chunks[ranked[0][0]]["start_line"] == 1


def test_code_retrieval_keeps_imports_and_module_settings():
    source = "import os\nMAX_RETRIES = 3\n\ndef should_retry(status):\n    return status >= 500\n"
    chunks = chunks_for_file("src/policy.py", source)
    assert len(chunks) == 2
    assert chunks[0]["symbol"] == "(module)"
    assert "MAX_RETRIES" in chunks[0]["content"]


def test_project_search_returns_source_and_context_excludes_target(monkeypatch, tmp_path):
    monkeypatch.setattr("app.projects.PROJECTS", tmp_path)
    monkeypatch.setattr("app.retrieval.PROJECTS", tmp_path)
    project = save_project({"src/retry.py": "def should_retry(status):\n    return status >= 400\n",
                            "tests/test_retry.py": "def test_retry():\n    assert should_retry(429)\n"}, "smoke")
    result = search_project(project["id"], "retry status 429")
    assert result["total_chunks"] == 2
    assert result["hits"][0]["path"] == "src/retry.py"
    assert "src/retry.py:1-2" in context_from_hits(result["hits"])
    assert "src/retry.py" not in context_from_hits(result["hits"], excluded_path="src/retry.py")
    other_files = search_project(project["id"], "retry status 429", excluded_path="src/retry.py")
    assert [hit["path"] for hit in other_files["hits"]] == ["tests/test_retry.py"]
    assert "已排除选中的文件" in other_files["scope_note"]


def test_single_file_project_reports_when_rag_adds_no_context(monkeypatch, tmp_path):
    monkeypatch.setattr("app.projects.PROJECTS", tmp_path)
    monkeypatch.setattr("app.retrieval.PROJECTS", tmp_path)
    project = save_project({"predict.py": "def predict(value):\n    return value\n"}, "single")
    result = search_project(project["id"], "修复预测错误", excluded_path="predict.py")
    assert result["hits"] == []
    assert result["mode"] == "无其他文件可检索"
    assert "RAG 不会增加代码上下文" in result["scope_note"]
