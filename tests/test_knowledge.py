from app.knowledge import case_context, list_cases, save_case, search_cases
from app.main import ProjectProposal, project_proposal
from app.projects import save_project


def test_error_cases_can_be_updated_and_retrieved(monkeypatch, tmp_path):
    monkeypatch.setattr("app.knowledge.DATA_PATH", tmp_path / "error_cases.json")
    monkeypatch.setattr("app.knowledge.PG_HOST", "")
    initial = list_cases()
    assert len(initial) >= 3
    case = save_case({"title": "ModuleNotFoundError 示例", "error_pattern": "ModuleNotFoundError: No module named xyz",
                      "cause": "运行环境没有安装 xyz", "solution": "在对应虚拟环境安装 xyz 并重跑测试",
                      "source": "人工复现记录", "verified": True})
    assert len(list_cases()) == len(initial) + 1
    matched = search_cases("ModuleNotFoundError: No module named xyz")
    assert any(hit["id"] == case["id"] for hit in matched["hits"])
    assert "已人工验证" in case_context([case])
    case["solution"] = "先确认虚拟环境，再安装 xyz 并重跑测试"
    save_case(case)
    assert len(list_cases()) == len(initial) + 1
    assert next(item for item in list_cases() if item["id"] == case["id"])["solution"] == case["solution"]


def test_unrelated_query_does_not_inject_error_case(monkeypatch, tmp_path):
    monkeypatch.setattr("app.knowledge.DATA_PATH", tmp_path / "error_cases.json")
    monkeypatch.setattr("app.knowledge.PG_HOST", "")
    assert search_cases("香蕉和海洋的颜色")["hits"] == []


def test_project_proposal_passes_matching_case_to_model(monkeypatch, tmp_path):
    monkeypatch.setattr("app.projects.PROJECTS", tmp_path / "projects")
    monkeypatch.setattr("app.retrieval.PROJECTS", tmp_path / "projects")
    monkeypatch.setattr("app.retrieval.PG_HOST", "")
    monkeypatch.setattr("app.knowledge.DATA_PATH", tmp_path / "error_cases.json")
    monkeypatch.setattr("app.knowledge.PG_HOST", "")
    project = save_project({"src/main.py": "def run(:\n    import xyz\n",
                            "src/helper.py": "def load_xyz():\n    return None\n"}, "integration")
    case = save_case({"title": "缺少 xyz 包", "error_pattern": "ModuleNotFoundError: No module named xyz",
                      "cause": "运行环境缺少 xyz 包", "solution": "确认虚拟环境后安装 xyz 包并重新运行",
                      "source": "验证案例", "verified": True})
    observed = {}
    monkeypatch.setattr("app.main.configured", lambda: True)

    def fake_propose(_issue, _path, _source, context):
        observed["context"] = context
        return {"patch": "diff --git a/src/main.py b/src/main.py", "model": "fake"}

    monkeypatch.setattr("app.main.propose_code_with_metrics", fake_propose)
    monkeypatch.setattr("app.main.evaluate_project_patch", lambda *_args: {
        "before": {"passed": True}, "after": {"passed": True}, "diff": "diff"})
    monkeypatch.setattr("app.main.classify", lambda _run: {"code": "syntax_only", "label": "语法通过", "detail": ""})
    monkeypatch.setattr("app.main.save", lambda run: run)
    run = project_proposal(project["id"], ProjectProposal(source_path="src/main.py",
        issue="运行时出现 ModuleNotFoundError: No module named xyz，请修复环境依赖"))
    assert case["id"] in observed["context"]
    assert "src/helper.py" in observed["context"]
    assert run["knowledge"]["hits"][0]["id"] == case["id"]


def test_syntax_clean_project_does_not_call_model(monkeypatch, tmp_path):
    monkeypatch.setattr("app.projects.PROJECTS", tmp_path / "projects")
    project = save_project({"src/main.py": "def run():\n    return 1\n"}, "clean")
    monkeypatch.setattr("app.main.configured", lambda: True)

    def unexpected_model(*_args):
        raise AssertionError("语法通过时不应调用模型")

    monkeypatch.setattr("app.main.propose_code_with_metrics", unexpected_model)
    monkeypatch.setattr("app.main.save", lambda run: run)
    run = project_proposal(project["id"], ProjectProposal(source_path="src/main.py",
        issue="请修复这个文件里的语法错误"))
    assert run["state"] == "no_change"
    assert run["before"] == run["after"]
    assert run["proposal"] == run["diff"] == ""
    assert run["classification"]["code"] == "no_change"
