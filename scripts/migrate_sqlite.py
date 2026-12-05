"""Copy older SQLite run records into the project PostgreSQL database."""

import sqlite3

from app.store import DB_PATH, PG_HOST, connect_postgres


def main():
    if not PG_HOST or not DB_PATH.exists():
        return
    with sqlite3.connect(DB_PATH) as source:
        try:
            rows = source.execute("SELECT id, created_at, task_id, mode, state, data FROM runs").fetchall()
        except sqlite3.OperationalError:
            return
    with connect_postgres() as target:
        for row in rows:
            target.execute("INSERT INTO runs VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING", row)
    print(f"已检查旧记录：{len(rows)} 条。")


if __name__ == "__main__":
    main()
