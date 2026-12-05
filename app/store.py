"""Small local run history database."""

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from .tasks import ROOT


DB_PATH = ROOT / "data" / "runs.sqlite3"
PG_HOST = os.getenv("AICODING_PG_HOST", "").strip()


def backend_name() -> str:
    return "PostgreSQL" if PG_HOST else "SQLite"


def connect_sqlite():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(DB_PATH)
    connection.row_factory = sqlite3.Row
    connection.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, task_id TEXT NOT NULL, mode TEXT NOT NULL, state TEXT NOT NULL, data TEXT NOT NULL)")
    return connection


def connect_postgres():
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError("已配置 PostgreSQL，但未安装 psycopg；请安装 requirements.txt") from exc
    connection = psycopg.connect(host=PG_HOST, port=55432, dbname="aicoding", connect_timeout=5)
    connection.execute("CREATE TABLE IF NOT EXISTS runs (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, task_id TEXT NOT NULL, mode TEXT NOT NULL, state TEXT NOT NULL, data TEXT NOT NULL)")
    connection.commit()
    return connection


def save(run: dict) -> dict:
    run.setdefault("id", str(uuid4()))
    run.setdefault("created_at", datetime.now(timezone.utc).isoformat())
    record = (run["id"], run["created_at"], run["task_id"], run["mode"], run["state"], json.dumps(run, ensure_ascii=False))
    if PG_HOST:
        with connect_postgres() as connection:
            connection.execute("INSERT INTO runs VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO UPDATE SET "
                               "state=EXCLUDED.state, data=EXCLUDED.data WHERE runs.state <> 'cancelled' "
                               "OR EXCLUDED.state='cancelled'", record)
    else:
        with connect_sqlite() as connection:
            connection.execute("INSERT INTO runs VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                               "state=excluded.state, data=excluded.data WHERE runs.state <> 'cancelled' "
                               "OR excluded.state='cancelled'", record)
    return run


def get(run_id: str) -> dict | None:
    if PG_HOST:
        with connect_postgres() as connection:
            row = connection.execute("SELECT data FROM runs WHERE id = %s", (run_id,)).fetchone()
        return _reconcile(json.loads(row[0])) if row else None
    with connect_sqlite() as connection:
        row = connection.execute("SELECT data FROM runs WHERE id = ?", (run_id,)).fetchone()
    return _reconcile(json.loads(row["data"])) if row else None


def _reconcile(run: dict) -> dict:
    """A web-server restart must not leave a background job running forever."""
    if run.get("state") != "running" or run.get("mode") not in {"benchmark", "benchmark_agent"}:
        return run
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(run["created_at"])).total_seconds()
    pid = run.get("worker_pid")
    alive = isinstance(pid, int)
    if alive:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
        except PermissionError:
            pass
    if alive and age < 3 * 3600:
        return run
    run["state"] = "failed"
    run["classification"] = {"code": "interrupted", "label": "任务已中断",
                             "detail": "后台服务已重启或任务超过 3 小时，原运行状态已结束；如需继续请重新提交。"}
    save(run)
    return run


def active_benchmark_run(task_id: str) -> dict | None:
    if PG_HOST:
        with connect_postgres() as connection:
            rows = connection.execute("SELECT data FROM runs WHERE task_id=%s AND state='running' "
                                      "AND mode IN ('benchmark', 'benchmark_agent') ORDER BY created_at DESC", (task_id,)).fetchall()
        records = [json.loads(row[0]) for row in rows]
    else:
        with connect_sqlite() as connection:
            rows = connection.execute("SELECT data FROM runs WHERE task_id=? AND state='running' "
                                      "AND mode IN ('benchmark', 'benchmark_agent') ORDER BY created_at DESC", (task_id,)).fetchall()
        records = [json.loads(row["data"]) for row in rows]
    return next((run for run in map(_reconcile, records) if run["state"] == "running"), None)


def list_runs() -> list[dict]:
    if PG_HOST:
        with connect_postgres() as connection:
            rows = connection.execute("SELECT data FROM runs ORDER BY created_at DESC LIMIT 50").fetchall()
        return [_reconcile(json.loads(row[0])) for row in rows]
    with connect_sqlite() as connection:
        rows = connection.execute("SELECT data FROM runs ORDER BY created_at DESC LIMIT 50").fetchall()
    return [_reconcile(json.loads(row["data"])) for row in rows]


def latest_agent_runs(task_id: str) -> dict:
    """Latest baseline and RAG attempts for the same benchmark task."""
    if PG_HOST:
        with connect_postgres() as connection:
            rows = connection.execute("SELECT data FROM runs WHERE task_id=%s AND mode='benchmark_agent' ORDER BY created_at DESC",
                                      (task_id,)).fetchall()
        records = [json.loads(row[0]) for row in rows]
    else:
        with connect_sqlite() as connection:
            rows = connection.execute("SELECT data FROM runs WHERE task_id=? AND mode='benchmark_agent' ORDER BY created_at DESC",
                                      (task_id,)).fetchall()
        records = [json.loads(row["data"]) for row in rows]
    result = {"baseline": None, "rag": None}
    for run in records:
        key = "rag" if run.get("rag_enabled") else "baseline"
        if result[key] is None:
            result[key] = {field: run.get(field) for field in
                           ("id", "created_at", "state", "classification", "model_metrics", "retrieval", "after")}
        if result["baseline"] is not None and result["rag"] is not None:
            break
    return result
