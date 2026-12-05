"""Project-scoped code retrieval with lexical recall and optional pgvector reranking."""

import ast
import json
import math
import os
import re
import subprocess
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .model import settings
from .projects import PROJECTS, load_project, read_file
from .store import PG_HOST, connect_postgres

DIMENSIONS = 256
EMBED_MODEL = os.getenv("RAG_EMBEDDING_MODEL", "text-embedding-v4")
MAX_VECTOR_CANDIDATES = 40
TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_]*|[\u4e00-\u9fff]{2,}")


def tokens(text: str) -> list[str]:
    result = []
    for token in TOKEN_RE.findall(text.lower()):
        result.append(token)
        if "_" in token:
            result.extend(part for part in token.split("_") if part)
    return result


def chunks_for_file(path: str, source: str) -> list[dict]:
    lines = source.splitlines()
    ranges = []
    if path.endswith(".py"):
        try:
            tree = ast.parse(source)
            for node in tree.body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    start = min([node.lineno] + [item.lineno for item in node.decorator_list])
                    ranges.append((start, node.end_lineno or node.lineno, node.name))
        except SyntaxError:
            pass
    if ranges:
        complete = []
        next_line = 1
        for start, end, symbol in ranges:
            if start > next_line and "\n".join(lines[next_line - 1:start - 1]).strip():
                complete.append((next_line, start - 1, "(module)"))
            complete.append((start, end, symbol))
            next_line = end + 1
        if next_line <= len(lines) and "\n".join(lines[next_line - 1:]).strip():
            complete.append((next_line, len(lines), "(module)"))
        ranges = complete
    else:
        ranges = [(1, len(lines), Path(path).name)] if lines else []
    result = []
    for start, end, symbol in ranges:
        for first in range(start, end + 1, 60):
            last = min(end, first + 69)
            content = "\n".join(lines[first - 1:last])[:5000]
            if content.strip():
                result.append({"path": path, "start_line": first, "end_line": last,
                               "symbol": symbol, "content": content})
            if last == end:
                break
    return result


def build_chunks(project_id: str) -> list[dict]:
    project = load_project(project_id)
    chunks = []
    for path in project["files"]:
        chunks.extend(chunks_for_file(path, read_file(project_id, path)))
    return chunks


def _index_path(project_id: str) -> Path:
    return PROJECTS / project_id / "rag_index.json"


def _pg_setup(connection) -> None:
    connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
    connection.execute("""CREATE TABLE IF NOT EXISTS rag_chunks (
        project_id TEXT NOT NULL, path TEXT NOT NULL, start_line INTEGER NOT NULL,
        end_line INTEGER NOT NULL, symbol TEXT NOT NULL, content TEXT NOT NULL,
        embedding vector(256), PRIMARY KEY (project_id, path, start_line, end_line))""")


def ensure_index(project_id: str) -> list[dict]:
    load_project(project_id)
    path = _index_path(project_id)
    if path.is_file():
        chunks = json.loads(path.read_text(encoding="utf-8"))
    else:
        chunks = build_chunks(project_id)
        path.write_text(json.dumps(chunks, ensure_ascii=False), encoding="utf-8")
    if PG_HOST:
        try:
            with connect_postgres() as connection:
                _pg_setup(connection)
                for item in chunks:
                    connection.execute("""INSERT INTO rag_chunks
                        (project_id,path,start_line,end_line,symbol,content) VALUES (%s,%s,%s,%s,%s,%s)
                        ON CONFLICT DO NOTHING""",
                        (project_id, item["path"], item["start_line"], item["end_line"],
                         item["symbol"], item["content"]))
        except Exception:
            # A missing extension must not prevent code navigation; search_project
            # reports the vector error and returns lexical hits instead.
            pass
    return chunks


def _lexical_rank(chunks: list[dict], query: str) -> list[tuple[int, float]]:
    terms = tokens(query)
    if not terms:
        return [(i, 0.0) for i in range(len(chunks))]
    docs = [Counter(tokens(c["path"] + " " + c["symbol"] + " " + c["content"])) for c in chunks]
    avg_length = sum(sum(d.values()) for d in docs) / max(len(docs), 1)
    df = Counter(term for d in docs for term in d)
    scores = []
    for i, doc in enumerate(docs):
        length = sum(doc.values())
        score = 0.0
        for term in set(terms):
            frequency = doc[term]
            if frequency:
                idf = math.log(1 + (len(docs) - df[term] + 0.5) / (df[term] + 0.5))
                score += idf * frequency * 2.2 / (frequency + 1.2 * (0.25 + 0.75 * length / max(avg_length, 1)))
        scores.append((i, score))
    return sorted(scores, key=lambda item: (-item[1], chunks[item[0]]["path"], chunks[item[0]]["start_line"]))


def _embed(texts: list[str]) -> list[list[float]]:
    active = settings()
    if not active or not active[2]:
        raise RuntimeError("未配置向量模型密钥")
    base_url, _model, key, _source = active
    vectors = []
    for offset in range(0, len(texts), 10):
        batch = texts[offset:offset + 10]
        payload = {"model": EMBED_MODEL, "input": batch, "dimensions": DIMENSIONS,
                   "encoding_format": "float"}
        request = Request(base_url.rstrip("/") + "/embeddings", data=json.dumps(payload).encode(),
                          headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
                          method="POST")
        try:
            with urlopen(request, timeout=60) as response:
                body = json.load(response)
        except (HTTPError, URLError, TimeoutError, ValueError) as exc:
            raise RuntimeError("向量接口不可用，请检查模型与网络配置") from exc
        data = sorted(body["data"], key=lambda item: item["index"])
        if len(data) != len(batch) or any(len(item["embedding"]) != DIMENSIONS for item in data):
            raise RuntimeError("向量接口返回的维度或数量不正确")
        vectors.extend(item["embedding"] for item in data)
    return vectors


def search_project(project_id: str, query: str, limit: int = 6,
                   excluded_path: str | None = None) -> dict:
    if not query.strip():
        raise ValueError("请输入检索问题")
    chunks = ensure_index(project_id)
    ranked = [(index, score) for index, score in _lexical_rank(chunks, query)
              if chunks[index]["path"] != excluded_path]
    candidates = ranked[:MAX_VECTOR_CANDIDATES]
    semantic = {}
    mode = "关键词检索" if candidates else "无其他文件可检索"
    warning = None
    if PG_HOST and candidates:
        try:
            with connect_postgres() as connection:
                _pg_setup(connection)
                missing = []
                for index, _score in candidates:
                    item = chunks[index]
                    row = connection.execute("""SELECT embedding IS NOT NULL FROM rag_chunks
                        WHERE project_id=%s AND path=%s AND start_line=%s AND end_line=%s""",
                        (project_id, item["path"], item["start_line"], item["end_line"])).fetchone()
                    if not row or not row[0]:
                        missing.append((index, item))
                if missing:
                    vectors = _embed([f"{item['path']} {item['symbol']}\n{item['content']}"[:5000]
                                      for _index, item in missing])
                    for (_index, item), vector in zip(missing, vectors):
                        connection.execute("""UPDATE rag_chunks SET embedding=%s::vector
                            WHERE project_id=%s AND path=%s AND start_line=%s AND end_line=%s""",
                            (json.dumps(vector), project_id, item["path"], item["start_line"], item["end_line"]))
                query_vector = json.dumps(_embed([query[:4000]])[0])
                for index, _score in candidates:
                    item = chunks[index]
                    row = connection.execute("""SELECT 1 - (embedding <=> %s::vector) FROM rag_chunks
                        WHERE project_id=%s AND path=%s AND start_line=%s AND end_line=%s""",
                        (query_vector, project_id, item["path"], item["start_line"], item["end_line"])).fetchone()
                    if row and row[0] is not None:
                        semantic[index] = max(0.0, float(row[0]))
            mode = f"关键词 + {EMBED_MODEL} 向量检索（pgvector）"
        except Exception as exc:
            warning = str(exc)
    lexical_max = max((score for _index, score in candidates), default=0) or 1
    reranked = sorted(candidates, key=lambda pair: -(0.5 * pair[1] / lexical_max +
                          0.5 * semantic.get(pair[0], 0))) if semantic else candidates
    hits = []
    for index, score in reranked[:limit]:
        item = chunks[index]
        hits.append({"path": item["path"], "start_line": item["start_line"],
                     "end_line": item["end_line"], "symbol": item["symbol"],
                     "content": item["content"][:1800], "lexical_score": round(score, 3),
                     "semantic_score": round(semantic[index], 3) if index in semantic else None})
    scope_note = ("已排除选中的文件：模型会直接收到该文件全文；这里仅提供其他文件的参考代码。"
                  if excluded_path and candidates else
                  "当前项目没有其他可用文件；模型只会收到选中文件全文，RAG 不会增加代码上下文。"
                  if excluded_path else "")
    return {"mode": mode, "total_chunks": len(chunks), "hits": hits,
            "warning": warning, "scope_note": scope_note}


def context_from_hits(hits: list[dict], excluded_path: str | None = None) -> str:
    parts = []
    for hit in hits:
        if hit["path"] == excluded_path:
            continue
        parts.append(f"--- {hit['path']}:{hit['start_line']}-{hit['end_line']} ({hit['symbol']}) ---\n{hit['content']}")
    return "\n\n".join(parts)[:12000]


def search_benchmark_image(image: str, query: str, limit: int = 6) -> dict:
    """Read source from the task's fixed-commit image; never read gold patches."""
    scanner = """import json, os
root='/testbed'; files=[]
for base, dirs, names in os.walk(root):
    dirs[:]=sorted(d for d in dirs if d not in {'.git','.venv','venv','node_modules','__pycache__','build','dist'})
    for name in sorted(names):
        if not name.endswith('.py'): continue
        path=os.path.join(base,name)
        try:
            if os.path.getsize(path)>100000: continue
            with open(path,encoding='utf-8') as f: content=f.read()
            files.append([os.path.relpath(path,root),content])
        except (OSError,UnicodeError): pass
        if len(files)>=350: break
    if len(files)>=350: break
print(json.dumps(files,ensure_ascii=False))"""
    process = subprocess.run(["docker", "run", "--rm", "--network", "none", "--read-only",
                              "--entrypoint", "python", image, "-c", scanner],
                             capture_output=True, text=True, timeout=180, check=False)
    if process.returncode:
        raise RuntimeError("无法读取真实仓库代码：" + process.stderr[-400:])
    files = json.loads(process.stdout)
    chunks = []
    for path, content in files:
        chunks.extend(chunks_for_file(path, content))
    ranked = _lexical_rank(chunks, query)
    candidates = ranked[:30]
    semantic = {}
    warning = None
    try:
        vectors = _embed([f"{chunks[i]['path']} {chunks[i]['symbol']}\n{chunks[i]['content']}"[:5000]
                          for i, _score in candidates] + [query[:4000]])
        target = vectors[-1]
        for (index, _score), vector in zip(candidates, vectors[:-1]):
            dot = sum(a * b for a, b in zip(vector, target))
            norm = math.sqrt(sum(a * a for a in vector) * sum(b * b for b in target))
            semantic[index] = max(0.0, dot / norm) if norm else 0.0
    except Exception as exc:
        warning = str(exc)
    lexical_max = max((score for _i, score in candidates), default=0) or 1
    reranked = sorted(candidates, key=lambda pair: -(0.5 * pair[1] / lexical_max +
                       0.5 * semantic.get(pair[0], 0))) if semantic else candidates
    hits = []
    for index, score in reranked[:limit]:
        item = chunks[index]
        hits.append({"path": item["path"], "start_line": item["start_line"],
                     "end_line": item["end_line"], "symbol": item["symbol"],
                     "content": item["content"][:1800], "lexical_score": round(score, 3),
                     "semantic_score": round(semantic[index], 3) if index in semantic else None})
    return {"mode": f"关键词 + {EMBED_MODEL} 向量检索" if semantic else "关键词检索",
            "total_chunks": len(chunks), "hits": hits, "warning": warning,
            "files_scanned": len(files)}
