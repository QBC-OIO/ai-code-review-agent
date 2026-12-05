"""Reproduce and test the bundled, trusted coding tasks."""

import os
import shutil
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .tasks import ROOT, Task


MAX_OUTPUT = 12000


def command(args: list[str], cwd: Path, timeout: int = 30, patch: str | None = None):
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": str(cwd),
        "TMPDIR": os.environ.get("TMPDIR", "/tmp"),
        "PYTHONPATH": str(cwd),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "LANG": "C.UTF-8",
    }
    started = time.monotonic()
    try:
        result = subprocess.run(args, input=patch, text=True, cwd=cwd, env=env,
                                capture_output=True, timeout=timeout, check=False)
        return {"exit_code": result.returncode,
                "output": (result.stdout + result.stderr)[-MAX_OUTPUT:],
                "duration_ms": round((time.monotonic() - started) * 1000)}
    except subprocess.TimeoutExpired:
        return {"exit_code": 124, "output": f"运行超过 {timeout} 秒，已停止。", "duration_ms": timeout * 1000}


@contextmanager
def workspace(task: Task):
    temporary_root = ROOT / "data" / "tmp"
    temporary_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="aicoding-task-", dir=temporary_root) as temporary:
        root = Path(temporary).resolve()
        shutil.copytree(task.fixture, root, dirs_exist_ok=True)
        for args in (
            ["git", "init", "-q"],
            ["git", "add", "src", "tests"],
            ["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid",
             "commit", "-qm", "baseline"],
        ):
            result = command(args, root)
            if result["exit_code"] != 0:
                raise RuntimeError(result["output"])
        yield root


def run_tests(root: Path):
    return command([sys.executable, "-m", "pytest", "-q", "tests"], root, timeout=25)


def clean_patch(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1]).strip()
    return text + "\n"


def validate_patch(patch: str, task: Task, root: Path) -> None:
    if len(patch) > 12000:
        raise ValueError("补丁超过 12 KB")
    expected = f"diff --git a/{task.source_path} b/{task.source_path}"
    headers = [line for line in patch.splitlines() if line.startswith("diff --git ")]
    if headers != [expected]:
        raise ValueError(f"补丁只能修改 {task.source_path}")
    if any(line.startswith(("new file mode", "deleted file mode", "rename from", "rename to",
                            "GIT binary patch", "Binary files", "--- /dev/null", "+++ /dev/null"))
           for line in patch.splitlines()):
        raise ValueError("不允许新增、删除、重命名或二进制文件")
    result = command(["git", "apply", "--recount", "--check", "-"], root, patch=patch)
    if result["exit_code"] != 0:
        raise ValueError("补丁无法应用到初始代码：" + result["output"][-700:])


def reproduce(task: Task) -> dict:
    with workspace(task) as root:
        return run_tests(root)


def evaluate_patch(task: Task, patch: str, isolated: bool = False) -> dict:
    with workspace(task) as root:
        if isolated:
            from .evaluation import docker_ready, docker_test
            if not docker_ready():
                raise RuntimeError("模型补丁测试需要 Docker 测试镜像；请按 README 启动并构建镜像")
            root.chmod(0o755)
            for path in root.rglob("*"):
                path.chmod(0o755 if path.is_dir() else 0o644)
            test = docker_test
        else:
            test = run_tests
        before = test(root)
        patch = clean_patch(patch)
        validate_patch(patch, task, root)
        applied = command(["git", "apply", "--recount", "-"], root, patch=patch)
        if applied["exit_code"] != 0:
            raise RuntimeError(applied["output"])
        after = test(root)
        diff = command(["git", "diff", "--", task.source_path], root)["output"]
        return {"before": before, "after": after, "diff": diff,
                "passed": before["exit_code"] != 0 and after["exit_code"] == 0}
