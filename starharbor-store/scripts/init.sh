#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
# 不需要宿主机安装Python。以当前用户运行避免.env属于root。
docker run --rm --network none \
  --user "$(id -u):$(id -g)" \
  -v "$PWD:/setup" -w /setup \
  python:3.12.12-slim-bookworm python scripts/init.py
