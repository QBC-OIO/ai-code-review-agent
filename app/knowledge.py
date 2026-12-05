"""Editable error-case library backed by a JSON file and optional pgvector index."""

import hashlib
import json
import threading
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .retrieval import DIMENSIONS, EMBED_MODEL, _embed, _lexical_rank, tokens
from .store import PG_HOST, connect_postgres
from .tasks import ROOT

SEED_PATH = ROOT / "knowledge" / "seed_cases.json"
DATA_PATH = ROOT / "data" / "error_cases.json"
LOCK = threading.RLock()
GENERIC_TERMS = {"error", "failed", "failure", "file", "name", "module", "test",
                 "python", "code", "invalid", "cannot", "could", "not", "no", "to"}


def _write(cases: list[dict]) -> None:
    DATA_PATH.parent.mkdir(parents=True, exist_ok=True)
    temporary = DATA_PATH.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(cases, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(DATA_PATH)


def list_cases() -> list[dict]:
    with LOCK:
        if not DATA_PATH.exists():
            _write(json.loads(SEED_PATH.read_text(encoding="utf-8")))
        cases = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    return sorted(cases, key=lambda case: case["updated_at"], reverse=True)


def save_case(data: dict) -> dict:
    fields = {"title": (4, 120), "error_pattern": (5, 500),
              "cause": (5, 1500), "solution": (5, 2500), "source": (0, 300)}
    cleaned = {}
    for field, (minimum, maximum) in fields.items():
        value = str(data.get(field, "")).strip()
        if not minimum <= len(value) <= maximum:
            raise ValueError(f"{field} 长度应为 {minimum} 至 {maximum} 字")
        cleaned[field] = value
    cleaned["verified"] = bool(data.get("verified", False))
    cleaned["auto_generated"] = bool(data.get("auto_generated", False))
    cleaned["auto_fingerprint"] = str(data.get("auto_fingerprint", ""))[:64] if cleaned["auto_generated"] else ""
    with LOCK:
        cases = list_cases()
        case_id = str(data.get("id") or uuid4())
        index = next((i for i, case in enumerate(cases) if case["id"] == case_id), None)
        if data.get("id") and index is None:
            raise ValueError("要修改的案例不存在")
        cleaned.update(id=case_id, updated_at=datetime.now(timezone.utc).isoformat())
        if index is None:
            cases.append(cleaned)
        else:
            cases[index] = cleaned
        _write(cases)
    return cleaned


def _case_text(case: dict) -> str:
    return (f"{case['title']}\n错误特征：{case['error_pattern']}\n"
            f"可能原因：{case['cause']}\n处理方法：{case['solution']}")


def _setup(connection) -> None:
    connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
    connection.execute(f"""CREATE TABLE IF NOT EXISTS error_kb (
        id TEXT PRIMARY KEY, case_text TEXT NOT NULL, content_hash TEXT NOT NULL,
        embedding vector({DIMENSIONS}))""")


def search_cases(query: str, limit: int = 4) -> dict:
    cases = list_cases()
    chunks = [{"path": case["id"], "start_line": 0,
               "symbol": case["title"], "content": _case_text(case)}
              for case in cases]
    ranked = _lexical_rank(chunks, query)[:40] if query.strip() else []
    semantic = {}
    warning = None
    mode = "关键词检索"
    if PG_HOST and ranked:
        try:
            with connect_postgres() as connection:
                _setup(connection)
                missing = []
                for index, _score in ranked:
                    case = cases[index]
                    content = _case_text(case)
                    digest = hashlib.sha256(content.encode()).hexdigest()
                    row = connection.execute("SELECT content_hash, embedding IS NOT NULL FROM error_kb WHERE id=%s",
                                             (case["id"],)).fetchone()
                    if not row or row[0] != digest or not row[1]:
                        missing.append((index, case, content, digest))
                if missing:
                    vectors = _embed([item[2][:5000] for item in missing])
                    for (_index, case, content, digest), vector in zip(missing, vectors):
                        connection.execute("""INSERT INTO error_kb (id,case_text,content_hash,embedding)
                            VALUES (%s,%s,%s,%s::vector) ON CONFLICT (id) DO UPDATE SET
                            case_text=EXCLUDED.case_text,content_hash=EXCLUDED.content_hash,
                            embedding=EXCLUDED.embedding""",
                            (case["id"], content, digest, json.dumps(vector)))
                query_vector = json.dumps(_embed([query[:4000]])[0])
                for index, _score in ranked:
                    row = connection.execute("SELECT 1-(embedding <=> %s::vector) FROM error_kb WHERE id=%s",
                                             (query_vector, cases[index]["id"])).fetchone()
                    if row and row[0] is not None:
                        semantic[index] = max(0.0, float(row[0]))
            mode = f"关键词 + {EMBED_MODEL} 向量检索（pgvector）"
        except Exception as exc:
            warning = str(exc)
    lexical_max = max((score for _i, score in ranked), default=0) or 1
    ordered = sorted(ranked, key=lambda pair: -(0.5 * pair[1] / lexical_max +
                     0.5 * semantic.get(pair[0], 0))) if semantic else ranked
    hits = []
    query_terms = set(tokens(query)) - GENERIC_TERMS
    for index, score in ordered:
        case = cases[index]
        signature_terms = set(tokens(case["error_pattern"])) - GENERIC_TERMS
        if not (query_terms & signature_terms) and semantic.get(index, 0) < 0.62:
            continue
        hits.append({**case, "lexical_score": round(score, 3),
                     "semantic_score": round(semantic[index], 3) if index in semantic else None})
        if len(hits) >= limit:
            break
    return {"mode": mode, "total_cases": len(cases), "hits": hits, "warning": warning}


def case_context(hits: list[dict]) -> str:
    return "\n\n".join(
        f"[经验案例 {item['id']}，{'已人工验证' if item['verified'] else '未验证'}；来源：{item['source'] or '未填写'}]\n"
        f"{_case_text(item)}"
        for item in hits
    )[:8000]
