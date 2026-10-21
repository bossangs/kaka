#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] || { echo '缺少 .env'; exit 1; }
umask 077
dest="$(pwd)/backups/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$dest"
# 停站前先准备镜像；备份中包含用户数据及应用密钥。
docker pull alpine:3.22 >/dev/null
volume="${COMPOSE_PROJECT_NAME:-starharbor}_shop-data"
docker volume inspect "$volume" >/dev/null
cp .env "$dest/env.backup"
docker compose stop mailer shop
trap 'docker compose start shop mailer >/dev/null' EXIT
docker run --rm --network none -v "$volume:/source:ro" -v "$dest:/backup" alpine:3.22 \
  sh -c 'cd /source && tar czf /backup/shop-data.tgz .'
printf '已完成一致性备份：%s；包含密钥，请勿上传公开仓库。\n' "$dest"
