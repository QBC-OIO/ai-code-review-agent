"""Classify outcomes and execute imported Python tests in a constrained container."""

import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from .core import clean_patch, command
from .projects import PROJECTS, changed_paths, load_project
from .tasks import ROOT


TEST_IMAGE = "aicoding-pytest:3.11"


def docker_ready() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        return subprocess.run(["docker", "image", "inspect", TEST_IMAGE],
                              capture_output=True, timeout=5, check=False).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def docker_test(root: Path, workdir: str = "/workspace") -> dict:
    args = ["docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL",
            "--security-opt", "no-new-privileges", "--memory", "1g", "--cpus", "2",
            "--pids-limit", "128", "--read-only", "--tmpfs", "/tmp:rw,noexec,nosuid,size=128m",
            "--user", "65534:65534", "--mount", f"type=bind,src={root},dst=/workspace,readonly",
            "--workdir", workdir, "--env", "PYTHONDONTWRITEBYTECODE=1",
            "--env", "PYTEST_DISABLE_PLUGIN_AUTOLOAD=1", TEST_IMAGE,
            "python", "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    started = time.monotonic()
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=90, check=False)
        return {"exit_code": result.returncode,
                "output": (result.stdout + result.stderr)[-12000:],
                "duration_ms": round((time.monotonic() - started) * 1000)}
    except subprocess.TimeoutExpired:
        return {"exit_code": 124, "output": "容器运行超过 90 秒，已停止。", "duration_ms": 90000}


def test_imported_patch(project_id: str, source_path: str, patch: str) -> dict:
    project = load_project(project_id)
    if source_path not in project["python_files"]:
        raise ValueError("目标文件不在项目中")
    if changed_paths(project, patch) != [source_path]:
        raise ValueError("当前单文件测试只能修改指定文件")
    return test_imported_diff(project_id, patch)


def test_imported_diff(project_id: str, patch: str) -> dict:
    project = load_project(project_id)
    paths = changed_paths(project, patch)
    if not any("tests" in Path(path).parts and Path(path).name.startswith("test_") and path.endswith(".py")
               for path in project["files"]):
        raise ValueError("项目没有 tests/test_*.py；请上传包含 pytest 测试的项目")
    if not docker_ready():
        raise RuntimeError("Docker 测试镜像尚未就绪；请先安装并启动 Docker，再按 README 构建 aicoding-pytest:3.11")
    temporary_root = ROOT / "data" / "tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aicoding-container-", dir=temporary_root) as temporary:
        root = Path(temporary).resolve()
        shutil.copytree(PROJECTS / project_id, root, dirs_exist_ok=True)
        root.chmod(0o755)
        # The container runs as an unprivileged user. Only its temporary copy is mounted.
        for path in root.rglob("*"):
            if path.is_dir():
                path.chmod(0o755)
            elif path.is_file():
                path.chmod(0o644)
        first_parts = {Path(path).parts[0] for path in project["files"]}
        workdir = f"/workspace/{next(iter(first_parts))}" if len(first_parts) == 1 and all("/" in path for path in project["files"]) else "/workspace"
        before = docker_test(root, workdir=workdir)
        for args in (["git", "init", "-q"], ["git", "add", "."],
                     ["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid",
                      "commit", "-qm", "baseline"]):
            result = command(args, root)
            if result["exit_code"]:
                raise RuntimeError(result["output"])
        checked = command(["git", "apply", "--recount", "--check", "-"], root, patch=clean_patch(patch))
        if checked["exit_code"]:
            raise ValueError("补丁无法应用到原始项目：" + checked["output"][-700:])
        applied = command(["git", "apply", "--recount", "-"], root, patch=clean_patch(patch))
        if applied["exit_code"]:
            raise ValueError(applied["output"])
        actual = command(["git", "diff", "--name-only"], root)["output"].splitlines()
        if set(actual) != set(paths):
            raise ValueError("补丁实际修改文件与声明不一致")
        tests_modified = [p for p in paths if "tests" in Path(p).parts and Path(p).name.startswith("test_") and p.endswith(".py")]
        for path in tests_modified:
            shutil.copyfile(PROJECTS / project_id / path, root / path)
        after = docker_test(root, workdir=workdir)
        return {"before": before, "after": after, "diff": clean_patch(patch),
                "tests_modified": tests_modified,
                "passed": after["exit_code"] == 0}


def test_project_snapshot(project_id: str) -> dict:
    """Run the uploaded project's existing tests without changing its files."""
    project = load_project(project_id)
    if not any("tests" in Path(p).parts and Path(p).name.startswith("test_") and p.endswith(".py")
               for p in project["files"]):
        raise ValueError("项目没有 tests/test_*.py")
    if not docker_ready():
        raise RuntimeError("Docker 测试镜像尚未就绪")
    temporary_root = ROOT / "data" / "tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aicoding-snapshot-", dir=temporary_root) as temporary:
        root = Path(temporary).resolve()
        shutil.copytree(PROJECTS / project_id, root, dirs_exist_ok=True)
        root.chmod(0o755)
        for path in root.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o644)
        first_parts = {Path(path).parts[0] for path in project["files"]}
        workdir = f"/workspace/{next(iter(first_parts))}" if len(first_parts) == 1 and all("/" in path for path in project["files"]) else "/workspace"
        result = docker_test(root, workdir=workdir)
        return {"before": result, "after": result, "passed": result["exit_code"] == 0,
                "snapshot": True}


def classify(run: dict) -> dict:
    if run.get("state") == "no_change":
        return {"code": "no_change", "label": "无需语法修复",
                "detail": "所选文件语法检查通过，未调用模型，也未修改代码；此结果不判断逻辑错误。"}
    if run.get("state") == "proposed":
        return {"code": "awaiting_test", "label": "待测试", "detail": "已生成补丁，尚未运行测试。"}
    if run.get("mode") == "imported_model" and not run.get("test_after"):
        return {"code": "syntax_only", "label": "仅完成语法检查", "detail": "尚未运行项目测试，不能判断修复是否正确。"}
    before = run.get("test_before") or (run.get("before") if run.get("mode") != "imported_model" else None)
    after = run.get("test_after") or (run.get("after") if run.get("mode") != "imported_model" else None)
    if not before or not after:
        return {"code": "incomplete", "label": "评测未完成", "detail": "缺少修复前或修复后的测试记录。"}
    if before["exit_code"] == 124 or after["exit_code"] == 124:
        return {"code": "timeout", "label": "测试超时", "detail": "测试在时间限制内没有结束。"}
    if before["exit_code"] == 0:
        return {"code": "baseline_passed", "label": "故障未复现", "detail": "修复前测试已通过，需要检查测试是否覆盖问题。"}
    if after["exit_code"] == 0:
        return {"code": "fixed", "label": "目标测试通过", "detail": "修复前失败、修复后通过；仍需审查其他功能是否受影响。"}
    output = after.get("output", "")
    if "ModuleNotFoundError" in output or "ImportError" in output:
        return {"code": "dependency", "label": "缺少依赖", "detail": "测试容器缺少项目依赖；不能用本次结果判断补丁。"}
    if "SyntaxError" in output or "IndentationError" in output:
        return {"code": "syntax", "label": "语法错误", "detail": "补丁引入了无法解析的 Python 代码。"}
    return {"code": "tests_failed", "label": "测试仍失败", "detail": "查看修复后日志，确认断言、边界条件或环境问题。"}
