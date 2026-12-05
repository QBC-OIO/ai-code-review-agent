"""Exercise the uploaded-project Docker path with the bundled pagination fixture."""

import json
import shutil
from uuid import uuid4

from app.evaluation import test_imported_patch
from app.projects import PROJECTS
from app.tasks import ROOT


def main():
    project_id = str(uuid4())
    folder = PROJECTS / project_id
    fixture = ROOT / "fixtures" / "pagination"
    shutil.copytree(fixture, folder)
    metadata = {"id": project_id, "name": "Docker 验证用临时项目",
                "files": ["src/pagination.py", "tests/test_pagination.py"],
                "python_files": ["src/pagination.py", "tests/test_pagination.py"]}
    (folder / "project.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    try:
        patch = (ROOT / "solutions" / "pagination.diff").read_text(encoding="utf-8")
        result = test_imported_patch(project_id, "src/pagination.py", patch)
        print("修复前退出码:", result["before"]["exit_code"])
        print("修复后退出码:", result["after"]["exit_code"])
        print("修复后输出:", result["after"]["output"].strip()[-500:])
        assert result["passed"], "容器测试未达到修复前失败、修复后通过"
    finally:
        shutil.rmtree(folder)


if __name__ == "__main__":
    main()
