"""Import and inspect local Python projects without executing their code."""

import ast
import io
import json
import shutil
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from types import SimpleNamespace
from uuid import UUID, uuid4

from .core import clean_patch, command, validate_patch
from .tasks import ROOT


PROJECTS = ROOT / "data" / "projects"
MAX_UPLOAD = 30 * 1024 * 1024
MAX_TOTAL = 50 * 1024 * 1024
MAX_FILE = 1024 * 1024
MAX_FILES = 500
ALLOWED = {".py", ".md", ".txt", ".toml", ".yaml", ".yml", ".json", ".ini", ".cfg",
           ".js", ".jsx", ".ts", ".tsx", ".html", ".css"}
SKIP_PARTS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache",
              ".pytest_cache", "dist", "build", "logs", "checkpoints", "outputs"}


def safe_path(name: str) -> str | None:
    name = name.replace("\\", "/")
    path = PurePosixPath(name)
    if (not name or name.startswith("/") or "\x00" in name or
            any(part in {"", ".", ".."} for part in name.split("/"))):
        raise ValueError(f"不安全的文件路径：{name[:100]}")
    if any(part in SKIP_PARTS or part.startswith(".") for part in path.parts):
        return None
    if path.suffix.lower() not in ALLOWED:
        return None
    return path.as_posix()


def normalize(files: list[tuple[str, bytes]]) -> dict[str, str]:
    result = {}
    total = 0
    for name, raw in files:
        path = safe_path(name)
        if path is None:
            continue
        if path in result:
            raise ValueError(f"存在重复文件：{path}")
        if len(raw) > MAX_FILE:
            raise ValueError(f"单个文件超过 1 MB：{path}")
        total += len(raw)
        if total > MAX_TOTAL or len(result) >= MAX_FILES:
            raise ValueError("项目超过 50 MB 或 500 个支持的文件")
        try:
            result[path] = raw.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(f"文件不是 UTF-8 文本：{path}") from exc
    if not any(path.endswith(".py") for path in result):
        raise ValueError("项目中至少需要一个可读取的 Python 文件")
    return result


def import_zip(raw: bytes) -> dict[str, str]:
    if len(raw) > MAX_UPLOAD:
        raise ValueError("ZIP 文件不能超过 30 MB")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = []
            total = 0
            for info in archive.infolist():
                if info.is_dir():
                    continue
                # Never accept links, device files, or unusual Unix entries.
                kind = (info.external_attr >> 16) & 0o170000
                if kind not in {0, 0o100000}:
                    raise ValueError("ZIP 中包含链接或特殊文件")
                path = safe_path(info.filename)
                if path is None:
                    continue
                if info.file_size > MAX_FILE:
                    raise ValueError(f"单个文件超过 1 MB：{path}")
                total += info.file_size
                if total > MAX_TOTAL or len(entries) >= MAX_FILES:
                    raise ValueError("项目超过 50 MB 或 500 个支持的文件")
                entries.append((path, archive.read(info)))
    except zipfile.BadZipFile as exc:
        raise ValueError("不是有效的 ZIP 文件") from exc
    return normalize(entries)


def save_project(files: dict[str, str], name: str) -> dict:
    project_id = str(uuid4())
    folder = PROJECTS / project_id
    folder.mkdir(parents=True, exist_ok=False)
    try:
        for relative, content in files.items():
            target = folder / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        metadata = {"id": project_id, "name": name[:100],
                    "files": sorted(files), "python_files": sorted(p for p in files if p.endswith(".py"))}
        (folder / "project.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
        return metadata
    except Exception:
        shutil.rmtree(folder)
        raise


def load_project(project_id: str) -> dict:
    try:
        project_id = str(UUID(project_id))
        return json.loads((PROJECTS / project_id / "project.json").read_text(encoding="utf-8"))
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        raise ValueError("项目不存在") from exc


def recent_project() -> dict | None:
    if not PROJECTS.exists():
        return None
    candidates = sorted(PROJECTS.glob("*/project.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in candidates:
        try:
            return load_project(path.parent.name)
        except ValueError:
            continue
    return None


def read_file(project_id: str, relative: str) -> str:
    project = load_project(project_id)
    if relative not in project["files"]:
        raise ValueError("文件不在导入的项目中")
    return (PROJECTS / project["id"] / relative).read_text(encoding="utf-8")


def syntax_report(files: dict[str, str]) -> dict:
    errors = []
    checked = 0
    for path, source in sorted(files.items()):
        if not path.endswith(".py"):
            continue
        checked += 1
        try:
            ast.parse(source, filename=path)
        except SyntaxError as exc:
            errors.append({"path": path, "line": exc.lineno, "message": exc.msg})
    return {"checked_files": checked, "errors": errors, "passed": not errors,
            "note": "只检查 Python 语法；没有运行项目测试，也不能证明逻辑正确。"}


def evaluate_project_patch(project_id: str, source_path: str, patch: str) -> dict:
    project = load_project(project_id)
    if source_path not in project["python_files"]:
        raise ValueError("只能修改已导入的 Python 文件")
    origin = PROJECTS / project["id"]
    with tempfile.TemporaryDirectory(prefix="aicoding-import-") as temporary:
        root = Path(temporary)
        shutil.copytree(origin, root, dirs_exist_ok=True)
        for args in (["git", "init", "-q"], ["git", "add", "."],
                     ["git", "-c", "user.name=Demo", "-c", "user.email=demo@example.invalid",
                      "commit", "-qm", "baseline"]):
            result = command(args, root)
            if result["exit_code"]:
                raise RuntimeError(result["output"])
        before = syntax_report({p: read_file(project_id, p) for p in project["python_files"]})
        patch = clean_patch(patch)
        validate_patch(patch, SimpleNamespace(source_path=source_path), root)
        result = command(["git", "apply", "--recount", "-"], root, patch=patch)
        if result["exit_code"]:
            raise ValueError(result["output"])
        after = syntax_report({p: (root / p).read_text(encoding="utf-8") for p in project["python_files"]})
        diff = command(["git", "diff", "--", source_path], root)["output"]
        return {"before": before, "after": after, "diff": diff}


MAX_REVIEW_PATCH = 60000
MAX_CHANGED_FILES = 30


def changed_paths(project: dict, patch: str) -> list[str]:
    """Validate the declared paths of a multi-file patch against imported files."""
    if not patch.strip() or len(patch.encode("utf-8")) > MAX_REVIEW_PATCH:
        raise ValueError("项目补丁为空或超过 60 KB；请把大型改动拆成多个评审批次")
    paths = []
    for line in patch.splitlines():
        if line.startswith("diff --git "):
            parts = line.split(" ")
            if len(parts) != 4 or not parts[2].startswith("a/") or not parts[3].startswith("b/"):
                raise ValueError("Git diff 文件头格式不正确")
            left, right = parts[2][2:], parts[3][2:]
            if left != right or left not in project["files"]:
                raise ValueError("补丁只能修改已上传项目中存在的文件")
            if left in paths:
                raise ValueError(f"补丁重复修改文件：{left}")
            paths.append(left)
        if line.startswith(("new file mode", "deleted file mode", "rename from", "rename to",
                            "copy from", "copy to", "old mode", "new mode", "GIT binary patch",
                            "Binary files", "--- /dev/null", "+++ /dev/null")):
            raise ValueError("项目评审暂不接受新增、删除、重命名、权限变化或二进制文件")
    if not paths or len(paths) > MAX_CHANGED_FILES:
        raise ValueError("项目补丁需修改 1 至 30 个已上传文件")
    return paths


def evaluate_project_diff(project_id: str, patch: str) -> dict:
    """Apply a multi-file diff to an isolated copy; check syntax of every Python file."""
    project = load_project(project_id)
    patch = clean_patch(patch)
    paths = changed_paths(project, patch)
    with tempfile.TemporaryDirectory(prefix="aicoding-project-review-") as temporary:
        root = Path(temporary)
        shutil.copytree(PROJECTS / project["id"], root, dirs_exist_ok=True)
        for args in (["git", "init", "-q"], ["git", "add", "."],
                     ["git", "-c", "user.name=Review", "-c", "user.email=review@example.invalid",
                      "commit", "-qm", "baseline"]):
            result = command(args, root)
            if result["exit_code"]:
                raise RuntimeError(result["output"][-700:])
        before = syntax_report({p: (root / p).read_text(encoding="utf-8") for p in project["python_files"]})
        result = command(["git", "apply", "--recount", "--check", "-"], root, patch=patch)
        if result["exit_code"]:
            raise ValueError("补丁无法应用到原始项目：" + result["output"][-700:])
        applied = command(["git", "apply", "--recount", "-"], root, patch=patch)
        if applied["exit_code"]:
            raise ValueError("应用补丁失败：" + applied["output"][-700:])
        actual = command(["git", "diff", "--name-only"], root)["output"].splitlines()
        if set(actual) != set(paths):
            raise ValueError("补丁实际修改的文件与文件头不一致")
        after = syntax_report({p: (root / p).read_text(encoding="utf-8") for p in project["python_files"]})
        diff = patch
        changed = {p: (root / p).read_text(encoding="utf-8") for p in paths}
        return {"before": before, "after": after, "diff": diff,
                "changed_paths": paths, "changed_sources": changed,
                "project_files": len(project["files"]),
                "python_files": len(project["python_files"]),
                "tests_modified": any("tests" in Path(p).parts and Path(p).name.startswith("test_") for p in paths)}
