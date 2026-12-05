#!/usr/bin/env bash
set -euo pipefail

project_dir="$(cd "$(dirname "$0")/.." && pwd)"
if ! command -v docker >/dev/null || ! docker info --format '{{.ServerVersion}}' >/dev/null 2>&1; then
  echo "Docker 服务未就绪。请先启动系统上的 Docker 环境，再运行本脚本。" >&2
  exit 1
fi

cd "$project_dir"
docker build -t aicoding-pytest:3.11 docker/pytest
echo "Docker 测试镜像已就绪。"
