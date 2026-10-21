#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
[ -f .env ] || { echo '缺少 .env'; exit 1; }
umask 077
dest="$(pwd)/backups/$(date +%Y%m%d-%H%M%S)"
mkdir -p "$dest"
# 停站前先准备镜像；备份中包含用户数据及应用密钥。
docker pull alpine:3.22 >/dev/null
container="$(docker compose ps -a -q shop)"
[ -n "$container" ] || { echo '未找到 shop 容器；请使用运维文档的手动备份流程。'; exit 1; }
volume="$(docker inspect --format '{{range .Mounts}}{{if and (eq .Destination "/app/data") (eq .Type "volume")}}{{.Name}}{{end}}{{end}}' "$container")"
[ -n "$volume" ] || { echo '/app/data 不是命名卷；请按实际 bind mount 手动备份。'; exit 1; }
docker volume inspect "$volume" >/dev/null
cp .env "$dest/env.backup"
docker compose stop mailer shop
trap 'docker compose start shop mailer >/dev/null' EXIT
docker run --rm --network none -v "$volume:/source:ro" -v "$dest:/backup" alpine:3.22 \
  sh -c 'cd /source && tar czf /backup/shop-data.tgz .'
(cd "$dest" && sha256sum env.backup shop-data.tgz > SHA256SUMS)
printf '已完成一致性备份：%s；包含密钥，请勿上传公开仓库。\n' "$dest"
