#!/usr/bin/env bash
# 星屿 STARHARBOR 一键安装 / 更新脚本（Debian / Ubuntu / CentOS / Rocky / Alma）
#
# 安装：
#   bash <(curl -fsSL https://raw.githubusercontent.com/bossangs/kaka/main/starharbor-store/scripts/install.sh)
# 免交互：
#   DOMAIN=shop.example.com ADMIN_EMAIL=me@example.com bash <(curl -fsSL .../install.sh)
# 更新（先自动备份再拉取重建）：
#   bash /opt/starharbor/starharbor-store/scripts/install.sh update
#
# 可选环境变量：
#   DOMAIN        正式域名，填了就自动装 Caddy 并申请 HTTPS 证书；留空只在本机 127.0.0.1 运行
#   ADMIN_EMAIL   首次管理员邮箱
#   INSTALL_DIR   安装目录，默认 /opt/starharbor
#   HTTP_PORT     应用本机端口，默认 8080
#   BRANCH        Git 分支，默认 main
#   SKIP_FIREWALL=1  不改 ufw/firewalld 规则
set -euo pipefail

REPO_URL="${REPO_URL:-https://github.com/bossangs/kaka.git}"
BRANCH="${BRANCH:-main}"
INSTALL_DIR="${INSTALL_DIR:-/opt/starharbor}"
APP_DIR="$INSTALL_DIR/starharbor-store"
HTTP_PORT="${HTTP_PORT:-8080}"
ACTION="${1:-install}"

c_g='\033[32m'; c_y='\033[33m'; c_r='\033[31m'; c_0='\033[0m'
info() { printf "${c_g}[星屿]${c_0} %s\n" "$*"; }
warn() { printf "${c_y}[注意]${c_0} %s\n" "$*"; }
die()  { printf "${c_r}[错误]${c_0} %s\n" "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "请用 root 运行（sudo -i 后再执行）。"

PM=""
if command -v apt-get >/dev/null 2>&1; then PM=apt
elif command -v dnf >/dev/null 2>&1; then PM=dnf
elif command -v yum >/dev/null 2>&1; then PM=yum
else die "只支持 Debian/Ubuntu/CentOS/Rocky/Alma 系统。"; fi

pkg_install() {
  case "$PM" in
    apt) DEBIAN_FRONTEND=noninteractive apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$@" ;;
    dnf) dnf install -y -q "$@" ;;
    yum) yum install -y -q "$@" ;;
  esac
}

ask() { # ask 变量名 提示 默认值
  local __var="$1" __prompt="$2" __def="${3:-}" __val="${!1:-}"
  if [ -z "$__val" ] && [ -r /dev/tty ]; then
    read -r -p "$__prompt${__def:+ [$__def]}: " __val </dev/tty || true
  fi
  printf -v "$__var" '%s' "${__val:-$__def}"
}

set_env() { # set_env KEY VALUE  （写入/替换 .env 中的一行）
  local k="$1" v="$2" f="$APP_DIR/.env"
  if grep -q "^${k}=" "$f"; then
    local esc; esc=$(printf '%s' "$v" | sed -e 's/[\/&|]/\\&/g')
    sed -i "s|^${k}=.*|${k}=${esc}|" "$f"
  else
    printf '%s=%s\n' "$k" "$v" >> "$f"
  fi
}

get_env() { grep -E "^$1=" "$APP_DIR/.env" | tail -1 | cut -d= -f2-; }

need_base() {
  local miss=()
  for b in git curl; do command -v "$b" >/dev/null 2>&1 || miss+=("$b"); done
  [ ${#miss[@]} -eq 0 ] || { info "安装 ${miss[*]} ..."; pkg_install "${miss[@]}"; }
}

need_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    info "安装 Docker（官方脚本 get.docker.com）..."
    curl -fsSL https://get.docker.com | sh
  fi
  systemctl enable --now docker >/dev/null 2>&1 || true
  docker compose version >/dev/null 2>&1 || die "缺少 docker compose 插件，请先安装 docker-compose-plugin。"
}

wait_health() {
  info "等待服务启动..."
  for _ in $(seq 1 60); do
    if curl -fsS "http://127.0.0.1:${HTTP_PORT}/health" >/dev/null 2>&1; then return 0; fi
    sleep 3
  done
  docker compose -f "$APP_DIR/compose.yaml" logs --tail=50 shop || true
  die "3 分钟内健康检查未通过，上面是日志。"
}

setup_caddy() {
  local domain="$1"
  if ! command -v caddy >/dev/null 2>&1; then
    info "安装 Caddy ..."
    if [ "$PM" = apt ]; then
      pkg_install debian-keyring debian-archive-keyring apt-transport-https gnupg
      curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/gpg.key | gpg --dearmor --yes -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
      curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt > /etc/apt/sources.list.d/caddy-stable.list
      pkg_install caddy
    else
      pkg_install 'dnf-command(copr)' >/dev/null 2>&1 || true
      dnf copr enable -y @caddy/caddy >/dev/null 2>&1 || yum copr enable -y @caddy/caddy >/dev/null 2>&1 || true
      pkg_install caddy
    fi
  fi
  local cf=/etc/caddy/Caddyfile
  mkdir -p /etc/caddy; touch "$cf"
  if grep -qE "^[[:space:]]*${domain//./\\.}[[:space:]]*\{" "$cf"; then
    warn "Caddyfile 里已有 $domain 站点，保持不动。"
  else
    cp -a "$cf" "$cf.bak.$(date +%Y%m%d%H%M%S)"
    # 新装的 Caddy 自带默认 :80 站点，会和自动 HTTPS 冲突，空文件或仅默认配置时直接替换
    if ! grep -vE '^\s*(#|$)' "$cf" | grep -qv -E '^\s*(:80|root|file_server|\})'; then : > "$cf"; fi
    cat >> "$cf" <<CADDY

${domain} {
    encode gzip
    reverse_proxy 127.0.0.1:${HTTP_PORT}
}
CADDY
  fi
  caddy validate --config "$cf" --adapter caddyfile >/dev/null || die "Caddyfile 校验失败，已备份为 $cf.bak.*"
  systemctl enable --now caddy >/dev/null 2>&1
  systemctl reload caddy
}

open_firewall() {
  [ "${SKIP_FIREWALL:-0}" = 1 ] && return 0
  if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
    ufw allow 80/tcp >/dev/null; ufw allow 443/tcp >/dev/null
    info "ufw 已放行 80/443。"
  elif command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
    firewall-cmd -q --permanent --add-service=http --add-service=https && firewall-cmd -q --reload
    info "firewalld 已放行 80/443。"
  fi
  # 只放行已启用防火墙的端口，不会主动开启防火墙，避免锁住 SSH。
}

do_backup() {
  [ -f "$APP_DIR/.env" ] || return 0
  if docker compose -f "$APP_DIR/compose.yaml" ps -a -q shop 2>/dev/null | grep -q .; then
    info "更新前先做一致性备份（会短暂停站几秒）..."
    (cd "$APP_DIR" && bash scripts/backup.sh)
  fi
}

do_update() {
  [ -d "$APP_DIR/.git" ] || [ -d "$INSTALL_DIR/.git" ] || die "没找到安装目录 $INSTALL_DIR，请先安装。"
  need_base; need_docker
  do_backup
  info "拉取最新代码..."
  git -C "$INSTALL_DIR" fetch -q origin "$BRANCH"
  git -C "$INSTALL_DIR" checkout -q "$BRANCH"
  git -C "$INSTALL_DIR" pull -q --ff-only origin "$BRANCH" || die "本地有改动无法快进合并，请手动处理（git -C $INSTALL_DIR status）。"
  cd "$APP_DIR"
  HTTP_PORT="$(get_env HTTP_PORT || echo 8080)"; HTTP_PORT="${HTTP_PORT:-8080}"
  docker compose up -d --build --remove-orphans
  wait_health
  docker image prune -f >/dev/null 2>&1 || true
  info "更新完成：$(git -C "$INSTALL_DIR" log -1 --format='%h %s')"
}

do_install() {
  need_base; need_docker

  if [ -d "$INSTALL_DIR/.git" ]; then
    warn "$INSTALL_DIR 已存在，改为执行更新。"
    do_update; return
  fi
  [ ! -e "$INSTALL_DIR" ] || [ -z "$(ls -A "$INSTALL_DIR" 2>/dev/null)" ] || die "$INSTALL_DIR 不是空目录，请换 INSTALL_DIR。"

  ask DOMAIN "绑定域名（已解析到本机，留空则只在本机 127.0.0.1 运行）" ""
  ask ADMIN_EMAIL "管理员邮箱" "admin@example.local"
  DOMAIN="${DOMAIN#http://}"; DOMAIN="${DOMAIN#https://}"; DOMAIN="${DOMAIN%%/*}"

  info "下载源码到 $INSTALL_DIR ..."
  git clone -q --branch "$BRANCH" --single-branch "$REPO_URL" "$INSTALL_DIR"
  cd "$APP_DIR"

  info "生成随机密钥与管理员密码..."
  sh scripts/init.sh >/dev/null
  chmod 600 .env
  set_env ADMIN_EMAIL "$ADMIN_EMAIL"
  set_env HTTP_PORT "$HTTP_PORT"
  set_env BIND_ADDRESS 127.0.0.1
  if [ -n "$DOMAIN" ]; then
    set_env PUBLIC_BASE_URL "https://$DOMAIN"
    set_env SESSION_COOKIE_SECURE true
    set_env TRUSTED_PROXY_HOPS 1
  else
    set_env PUBLIC_BASE_URL "http://127.0.0.1:$HTTP_PORT"
    set_env SESSION_COOKIE_SECURE false
    set_env TRUSTED_PROXY_HOPS 0
  fi

  info "构建并启动（首次约 2–5 分钟）..."
  docker compose config --quiet
  docker compose up -d --build
  wait_health

  if [ -n "$DOMAIN" ]; then
    open_firewall
    setup_caddy "$DOMAIN"
    info "等待 HTTPS 证书..."
    ok=0
    for _ in $(seq 1 20); do
      if curl -fsS "https://$DOMAIN/health" >/dev/null 2>&1; then ok=1; break; fi
      sleep 6
    done
    [ "$ok" = 1 ] || warn "HTTPS 暂未就绪：检查域名 A 记录是否指向本机、云厂商安全组是否放行 80/443；排查：journalctl -u caddy --since=-10min"
    base="https://$DOMAIN"
  else
    base="http://127.0.0.1:$HTTP_PORT（远程服务器请用 ssh -L $HTTP_PORT:127.0.0.1:$HTTP_PORT 访问）"
  fi

  echo
  info "安装完成 🎉"
  echo "  前台：$base/"
  echo "  后台：$base/admin"
  echo "  管理员邮箱：$(get_env ADMIN_EMAIL)"
  echo "  初始密码：$(get_env ADMIN_PASSWORD)"
  echo "  （密码只显示这一次，也保存在 $APP_DIR/.env；登录后请立即在后台修改）"
  echo
  echo "  更新：bash $APP_DIR/scripts/install.sh update"
  echo "  备份：bash $APP_DIR/scripts/backup.sh   （也可在后台「系统」面板一键备份）"
  warn "务必把 $APP_DIR/.env 和数据库备份一起保存，丢了 APP_SECRET_KEY 支付等配置将无法解密。"
}

case "$ACTION" in
  install) do_install ;;
  update)  do_update ;;
  backup)  do_backup ;;
  *) die "用法：install.sh [install|update|backup]" ;;
esac
