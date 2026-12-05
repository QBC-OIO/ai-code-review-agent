#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "$0")/.." && pwd)"
pg_bin="${AICODING_PG_BIN:-/Applications/Postgres.app/Contents/Versions/16/bin}"
if [[ ! -x "$pg_bin/pg_ctl" ]] && command -v pg_ctl >/dev/null; then
  pg_bin="$(dirname "$(command -v pg_ctl)")"
fi
pg_data="$project_dir/data/postgres16"
project_key="$(printf '%s' "$project_dir" | cksum | cut -d ' ' -f 1)"
socket_dir="${AICODING_PG_SOCKET_DIR:-/tmp/aicoding-pg-$(id -u)-$project_key}"
mkdir -p "$project_dir/data" "$socket_dir"
chmod 700 "$socket_dir"

if [[ ! -x "$pg_bin/pg_ctl" ]]; then
  echo "未找到 Postgres.app 16。请先安装 PostgreSQL，或直接运行 README 中的 SQLite 启动命令。" >&2
  exit 1
fi
if [[ ! -f "$pg_data/PG_VERSION" ]]; then
  "$pg_bin/initdb" -D "$pg_data" --auth-local=trust --auth-host=reject >/dev/null
  {
    printf "listen_addresses = ''\n"
    printf "port = 55432\n"
  } >> "$pg_data/postgresql.conf"
fi
printf "unix_socket_directories = '%s'\n" "$socket_dir" > "$pg_data/postgresql.auto.conf"
if ! "$pg_bin/pg_ctl" -D "$pg_data" status >/dev/null 2>&1; then
  "$pg_bin/pg_ctl" -D "$pg_data" -l "$project_dir/data/postgres.log" start
fi
if ! "$pg_bin/psql" -h "$socket_dir" -p 55432 -d postgres -Atqc "SELECT 1 FROM pg_database WHERE datname='aicoding'" | grep -qx 1; then
  "$pg_bin/createdb" -h "$socket_dir" -p 55432 aicoding
fi

export AICODING_PG_HOST="$socket_dir"
cd "$project_dir"
.venv/bin/python -m scripts.migrate_sqlite
exec .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port "${APP_PORT:-8090}"
