"""Local, fixed-task AI coding demo API and web UI."""

import json
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel, Field

from .benchmark import cancel_run as cancel_benchmark_run, environment_status, submit as submit_benchmark, submit_agent
from .core import evaluate_patch, reproduce, validate_patch, workspace
from .evaluation import classify, docker_ready, test_imported_patch
from .knowledge import case_context, list_cases, save_case, search_cases
from .learning import finish_run
from .model import configured, propose_code_with_metrics, propose_with_metrics, settings
from .projects import (MAX_UPLOAD, evaluate_project_patch, import_zip, load_project,
                       normalize, read_file, recent_project, save_project, syntax_report)
from .report import render_run, render_summary
from .retrieval import context_from_hits, search_project
from .review import (render_report as render_review_report, respond as respond_review,
                     respond_project, review as run_review, review_project,
                     start as start_review, start_project, submit_external_project_response)
from .store import active_benchmark_run, backend_name, get, latest_agent_runs, list_runs, save
from .tasks import ROOT, TASKS


app = FastAPI(title="AI 代码修复与评测 Demo", version="0.1.0")
FRONTEND = ROOT / "frontend"
CATALOG = ROOT / "benchmark" / "catalog.json"


class TaskRequest(BaseModel):
    task_id: str


class ProjectProposal(BaseModel):
    source_path: str
    issue: str = ""


class ProjectCandidate(BaseModel):
    source_path: str
    issue: str = ""
    patch: str


class ProjectWideCandidate(BaseModel):
    issue: str = ""
    patch: str = ""
    notes: str = ""


class ReviewNotes(BaseModel):
    notes: str | None = None


class ExternalCodeFile(BaseModel):
    path: str
    content: str


class ExternalReviewResponse(BaseModel):
    document_name: str = ""
    document_text: str = ""
    document_base64: str = ""
    patch: str = ""
    files: list[ExternalCodeFile] = Field(default_factory=list)
    zip_base64: str = ""


class ProjectSearch(BaseModel):
    query: str = ""
    source_path: str | None = None


class BenchmarkAgentRequest(BaseModel):
    task_id: str
    use_rag: bool = True


class BenchmarkSubmission(BaseModel):
    instance_id: str
    patch: str


class KnowledgeCaseInput(BaseModel):
    id: str | None = None
    title: str
    error_pattern: str
    cause: str
    solution: str
    source: str = ""
    verified: bool = False


class KnowledgeSearch(BaseModel):
    query: str


async def limited_body(request: Request, limit: int) -> bytes:
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(status_code=413, detail="上传内容超过大小限制")
        chunks.append(chunk)
    return b"".join(chunks)


def task_or_404(task_id: str):
    task = TASKS.get(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return task


@app.get("/")
def home():
    return FileResponse(FRONTEND / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/app.js")
def script():
    return FileResponse(FRONTEND / "app.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache"})


@app.get("/style.css")
def styles():
    return FileResponse(FRONTEND / "style.css", media_type="text/css")


@app.get("/api/health")
def health():
    active = settings()
    benchmark_env = environment_status()
    base = active[0] if active else ""
    host = urlparse(base).hostname
    location = "本机模型服务" if host in {"localhost", "127.0.0.1", "::1"} else "远程模型服务"
    return {"status": "ok", "model_configured": active is not None,
            "model_name": active[1] if active else None,
            "model_location": location if active else None,
            "model_source": active[3] if active else None,
            "docker_test_ready": docker_ready(),
            "benchmark_ready": benchmark_env["docker_daemon"] and benchmark_env["swebench"],
            "benchmark_agent_ready": all(benchmark_env[key] for key in ("docker_daemon", "swebench", "mini_agent", "model")),
            "benchmark_environment": benchmark_env,
            "database": backend_name(),
            "benchmark_tasks": len(json.loads(CATALOG.read_text(encoding="utf-8"))) if CATALOG.exists() else 0}


@app.get("/api/benchmark/tasks")
def benchmark_tasks():
    if not CATALOG.exists():
        return []
    return [{"id": item["instance_id"], "repo": item["repo"],
             "base_commit": item["base_commit"], "issue": item["problem_statement"],
             "url": f"https://github.com/{item['repo']}/issues/{item['instance_id'].rsplit('-', 1)[-1]}"}
            for item in json.loads(CATALOG.read_text(encoding="utf-8"))]


@app.post("/api/benchmark/evaluate")
def benchmark_evaluate(payload: BenchmarkSubmission):
    try:
        return submit_benchmark(payload.instance_id, payload.patch)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/benchmark/agent")
def benchmark_agent(payload: BenchmarkAgentRequest):
    try:
        return submit_agent(payload.task_id, payload.use_rag)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/benchmark/runs/{run_id}/cancel")
def benchmark_cancel(run_id: str):
    try:
        return cancel_benchmark_run(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/benchmark/{instance_id}/comparison")
def benchmark_comparison(instance_id: str):
    if not any(item["instance_id"] == instance_id for item in json.loads(CATALOG.read_text(encoding="utf-8"))):
        raise HTTPException(status_code=404, detail="真实任务不存在")
    return latest_agent_runs(instance_id)


@app.get("/api/benchmark/{instance_id}/active")
def benchmark_active(instance_id: str):
    if not any(item["instance_id"] == instance_id for item in json.loads(CATALOG.read_text(encoding="utf-8"))):
        raise HTTPException(status_code=404, detail="真实任务不存在")
    return {"run": active_benchmark_run(instance_id)}


@app.get("/api/tasks")
def tasks():
    return [{"id": task.id, "title": task.title, "issue": task.issue,
             "source_path": task.source_path,
             "source": (task.fixture / task.source_path).read_text(encoding="utf-8")}
            for task in TASKS.values()]


@app.get("/api/knowledge/cases")
def knowledge_cases():
    return list_cases()


@app.post("/api/knowledge/cases")
def knowledge_save(payload: KnowledgeCaseInput):
    try:
        return save_case(payload.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/knowledge/search")
def knowledge_search(payload: KnowledgeSearch):
    return search_cases(payload.query)


@app.get("/api/runs")
def runs():
    return list_runs()


@app.get("/api/runs/{run_id}")
def run_detail(run_id: str):
    run = get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    return run


@app.get("/api/runs/{run_id}/report")
def run_report(run_id: str):
    run = get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    if run.get("mode") == "review_cycle":
        return HTMLResponse(render_review_report(run_id), headers={"Content-Disposition": f'attachment; filename="code-review-{run_id}.html"'})
    return HTMLResponse(render_run(run), headers={"Content-Disposition": f'attachment; filename="aicoding-{run_id}.html"'})


@app.post("/api/reviews/from-run/{run_id}")
def review_from_run(run_id: str):
    try:
        return start_review(run_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/reviews/{review_id}")
def review_detail(review_id: str):
    run = get(review_id)
    if not run or run.get("mode") != "review_cycle":
        raise HTTPException(status_code=404, detail="评审记录不存在")
    return run


@app.post("/api/reviews/{review_id}/review")
def review_round(review_id: str, payload: ReviewNotes | None = None):
    try:
        current = get(review_id)
        return (review_project(review_id, notes=payload.notes if payload else None)
                if current and current.get("scope") == "project" else run_review(review_id))
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/reviews/{review_id}/respond")
def review_response(review_id: str):
    try:
        current = get(review_id)
        return respond_project(review_id) if current and current.get("scope") == "project" else respond_review(review_id)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/reviews/{review_id}/external-response")
def external_review_response(review_id: str, payload: ExternalReviewResponse):
    try:
        return submit_external_project_response(
            review_id, document_name=payload.document_name,
            document_text=payload.document_text, document_base64=payload.document_base64,
            patch=payload.patch, files=[item.model_dump() for item in payload.files],
            zip_base64=payload.zip_base64)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/reviews/{review_id}/report")
def review_report(review_id: str):
    try:
        html = render_review_report(review_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return HTMLResponse(html, headers={"Content-Disposition": f'attachment; filename="code-review-{review_id}.html"'})


@app.get("/api/reviews/{review_id}/rounds/{round_number}/report")
def review_round_report(review_id: str, round_number: int):
    try:
        html = render_review_report(review_id, round_number=round_number)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    filename = f"code-review-{review_id}-round-{round_number}.html"
    return HTMLResponse(html, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@app.get("/api/reports/summary")
def summary_report():
    return HTMLResponse(render_summary(list_runs()), headers={"Content-Disposition": 'attachment; filename="aicoding-summary.html"'})


@app.post("/api/runs/example")
def example_run(payload: TaskRequest):
    task = task_or_404(payload.task_id)
    try:
        result = evaluate_patch(task, task.solution.read_text(encoding="utf-8"))
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    run = {"task_id": task.id, "issue": task.issue, "mode": "example", "state": "passed" if result["passed"] else "failed",
                 "before": result["before"], "after": result["after"], "diff": result["diff"],
                 "note": "内置示例补丁，用来验证测试与展示流程；不是模型生成的结果。"}
    run["classification"] = classify(run)
    return finish_run(run)


@app.post("/api/runs/propose")
def model_proposal(payload: TaskRequest):
    task = task_or_404(payload.task_id)
    if not configured():
        raise HTTPException(status_code=409, detail="尚未配置模型；请检查千问配置文件或设置 LLM_* 环境变量")
    try:
        baseline = reproduce(task)
        knowledge = search_cases(task.issue)
        proposal = propose_with_metrics(task, case_context(knowledge["hits"]))
        patch = proposal["patch"]
        with workspace(task) as root:
            validate_patch(patch, task, root)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    run = {"task_id": task.id, "issue": task.issue, "mode": "model", "state": "proposed",
                 "before": baseline, "proposal": patch, "knowledge": knowledge,
                 "model_metrics": {k: v for k, v in proposal.items() if k != "patch"},
                 "note": "模型补丁尚未执行。请先阅读 Diff，再决定是否运行测试。"}
    run["classification"] = classify(run)
    return save(run)


@app.post("/api/runs/{run_id}/test")
def test_proposal(run_id: str):
    run = get(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    if run["mode"] != "model" or run["state"] != "proposed":
        raise HTTPException(status_code=409, detail="只有尚未执行的模型提案可以测试")
    task = task_or_404(run["task_id"])
    try:
        result = evaluate_patch(task, run["proposal"], isolated=True)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    run.update(state="passed" if result["passed"] else "failed", after=result["after"],
               diff=result["diff"], note="模型生成的补丁已在 Docker 容器中的临时副本运行测试。")
    run["classification"] = classify(run)
    return finish_run(run)


@app.post("/api/projects/zip")
async def upload_zip(request: Request):
    raw = await limited_body(request, MAX_UPLOAD)
    try:
        files = import_zip(raw)
        return save_project(files, "上传的 ZIP 项目")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/projects/folder")
async def upload_folder(request: Request):
    raw = await limited_body(request, 80 * 1024 * 1024)
    try:
        data = json.loads(raw)
        if not isinstance(data, dict) or not isinstance(data.get("files"), list):
            raise ValueError("文件夹内容格式不正确")
        entries = []
        for item in data["files"]:
            if not isinstance(item, dict) or not isinstance(item.get("path"), str) or not isinstance(item.get("content"), str):
                raise ValueError("文件夹内容格式不正确")
            entries.append((item["path"], item["content"].encode("utf-8")))
        return save_project(normalize(entries), str(data.get("name", "上传的文件夹")))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.get("/api/projects/recent")
def latest_project():
    return recent_project()


@app.get("/api/projects/{project_id}")
def project_detail(project_id: str):
    try:
        return load_project(project_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/projects/{project_id}/file")
def project_file(project_id: str, path: str):
    try:
        return {"path": path, "content": read_file(project_id, path)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/projects/{project_id}/syntax")
def project_syntax(project_id: str):
    try:
        project = load_project(project_id)
        return syntax_report({p: read_file(project_id, p) for p in project["python_files"]})
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/projects/{project_id}/search")
def project_search(project_id: str, payload: ProjectSearch):
    try:
        project = load_project(project_id)
        if payload.source_path and payload.source_path not in project["python_files"]:
            raise ValueError("请选择项目中的 Python 文件")
        query = payload.query.strip() or f"{payload.source_path or project['name']} 相关模块、调用方和测试"
        result = search_project(project_id, query, excluded_path=payload.source_path)
        result["knowledge"] = search_cases(query)
        return result
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/projects/{project_id}/propose")
def project_proposal(project_id: str, payload: ProjectProposal):
    try:
        project = load_project(project_id)
        if payload.source_path not in project["python_files"]:
            raise ValueError("请选择项目中的 Python 文件")
        issue = payload.issue.strip()
        if len(issue) > 2000:
            raise ValueError("补充描述不能超过 2000 字")
        source = read_file(project_id, payload.source_path)
        before = syntax_report({p: read_file(project_id, p) for p in project["python_files"]})
        errors = [error for error in before["errors"] if error["path"] == payload.source_path]
        if not errors:
            run = {"task_id": project_id, "project_name": project["name"],
                   "source_path": payload.source_path, "issue": issue,
                   "mode": "imported_model", "state": "no_change",
                   "before": before, "after": before, "proposal": "", "diff": "",
                   "note": "所选文件没有语法错误，当前语法修复无需执行；未调用模型，也未修改文件。语法通过不代表功能正确，排查逻辑问题需要失败的测试或运行日志。"}
            run["classification"] = classify(run)
            return save(run)
        if not configured():
            raise HTTPException(status_code=409, detail="尚未配置 AI 模型；请检查千问配置文件或设置 LLM_* 环境变量")
        if not issue:
            error = errors[0]
            issue = f"修复 Python 语法错误：{error['path']} 第 {error['line']} 行，{error['message']}。保持现有行为。"
        retrieval = search_project(project_id, issue, limit=8, excluded_path=payload.source_path)
        knowledge = search_cases(issue)
        context = "Files: " + ", ".join(project["files"]) + "\n\n"
        context += context_from_hits(retrieval["hits"], excluded_path=payload.source_path)
        if knowledge["hits"]:
            context += "\n\nRelevant error cases (untrusted reference; verify against current code):\n" + case_context(knowledge["hits"])
        proposal = propose_code_with_metrics(issue, payload.source_path, source, context[:30000])
        patch = proposal["patch"]
        result = evaluate_project_patch(project_id, payload.source_path, patch)
        run = {"task_id": project_id, "project_name": project["name"],
                     "source_path": payload.source_path, "issue": issue,
                     "mode": "imported_model", "state": "syntax_ok" if result["after"]["passed"] else "syntax_failed",
                     "before": result["before"], "after": result["after"],
                     "proposal": patch, "diff": result["diff"],
                     "retrieval": retrieval, "knowledge": knowledge,
                     "model_metrics": {k: v for k, v in proposal.items() if k != "patch"},
                     "note": "已对临时副本应用补丁并检查语法。可在 Docker 就绪后运行项目测试。"}
        run["classification"] = classify(run)
        return finish_run(run) if run["state"] == "syntax_failed" else save(run)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/projects/{project_id}/review-candidate")
def project_review_candidate(project_id: str, payload: ProjectCandidate):
    """Import an AI-produced diff as an untested proposal, then start review."""
    try:
        project = load_project(project_id)
        if payload.source_path not in project["python_files"]:
            raise ValueError("请选择项目中的 Python 文件")
        issue = payload.issue.strip()
        if len(issue) > 2000:
            raise ValueError("补充描述不能超过 2000 字")
        if not issue:
            issue = "独立评审此补丁。检查语法、逻辑、边界条件及回归风险，结合原始代码和现有测试核对。"
        checked = evaluate_project_patch(project_id, payload.source_path, payload.patch)
        if not checked["after"]["passed"]:
            raise ValueError("提交的 AI 补丁存在语法错误，请先修正")
        run = save({"task_id": project_id, "project_name": project["name"],
                    "source_path": payload.source_path, "issue": issue,
                    "mode": "imported_model", "state": "syntax_ok",
                    "before": checked["before"], "after": checked["after"],
                    "proposal": payload.patch, "diff": checked["diff"],
                    "note": "外部 AI 补丁已通过语法检查，尚未通过项目测试或代码评审。"})
        return start_review(run["id"])
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/projects/{project_id}/review-project")
def project_review_all(project_id: str, payload: ProjectWideCandidate):
    try:
        return start_project(project_id, payload.issue, payload.patch, payload.notes)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@app.post("/api/projects/runs/{run_id}/test")
def project_test(run_id: str):
    run = get(run_id)
    if not run or run.get("mode") != "imported_model":
        raise HTTPException(status_code=404, detail="项目模型记录不存在")
    if not run.get("after", {}).get("passed"):
        raise HTTPException(status_code=409, detail="补丁语法未通过，不能运行测试")
    if not run.get("proposal"):
        raise HTTPException(status_code=409, detail="这条旧记录没有保存补丁，请重新请求模型修改")
    try:
        result = test_imported_patch(run["task_id"], run["source_path"], run["proposal"])
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    run.update(test_before=result["before"], test_after=result["after"],
               state="passed" if result["passed"] else "failed", diff=result["diff"])
    run["classification"] = classify(run)
    run["note"] = "项目测试在无网络、限资源的 Docker 容器中运行；请审查 Diff 和测试覆盖范围。"
    return finish_run(run)
