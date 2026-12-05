from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Task:
    id: str
    title: str
    issue: str
    source_path: str
    fixture: Path
    solution: Path


TASKS = {
    "pagination": Task(
        id="pagination",
        title="修复分页边界错误",
        issue="page 从 1 开始计数。当前第一页跳过了前几个元素，第二页也错位。请只修改 src/pagination.py，使现有 pytest 测试通过。",
        source_path="src/pagination.py",
        fixture=ROOT / "fixtures" / "pagination",
        solution=ROOT / "solutions" / "pagination.diff",
    ),
    "retry_policy": Task(
        id="retry_policy",
        title="修复 HTTP 重试条件",
        issue="客户端只应对 5xx 和 429 重试，且不应超过最大尝试次数。当前实现会重试普通 4xx，边界次数也有错误。请只修改 src/retry_policy.py，使现有 pytest 测试通过。",
        source_path="src/retry_policy.py",
        fixture=ROOT / "fixtures" / "retry_policy",
        solution=ROOT / "solutions" / "retry_policy.diff",
    ),
}
