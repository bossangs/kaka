# STARHARBOR 安装与首次上线

## 0. 一键安装（推荐）

新服务器（Debian/Ubuntu/CentOS/Rocky/Alma，root，至少 2 核 2GB）。先把域名 A 记录解析到服务器 IP，云厂商安全组放行 80/443，然后执行：

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/bossangs/kaka/main/starharbor-store/scripts/install.sh)
```

按提示输入域名和管理员邮箱即可：脚本会自动安装 Docker、拉代码、生成随机密钥、启动商城、安装 Caddy 并申请 HTTPS 证书、设置 `TRUSTED_PROXY_HOPS=1`，最后打印后台地址和初始密码（只显示一次，也保存在 `.env`）。免交互：

```bash
DOMAIN=shop.example.com ADMIN_EMAIL=me@example.com bash <(curl -fsSL https://raw.githubusercontent.com/bossangs/kaka/main/starharbor-store/scripts/install.sh)
```

以后更新（自动先备份再拉取重建）：`bash /opt/starharbor/starharbor-store/scripts/install.sh update`。域名留空则只在本机 127.0.0.1 运行。脚本只会给**已启用**的 ufw/firewalld 放行 80/443，不会主动开启防火墙；已有 Caddy 站点时只追加新站块并先备份 Caddyfile。

下文是手动安装的详细步骤，一键安装出问题时对照排查。


本文仅用于已授权主机；将 `/opt/starharbor`、`shop.example.com` 换成自己的值。不要公开真实 IP、域名、凭据、`.env` 或数据库内容。

## 1. 边界

- Ubuntu 22.04/24.04 或 Debian 12/13，至少 2 vCPU、2 GiB 内存、sudo、足够磁盘。
- SQLite 是单写者；Compose 只运行一套 `shop` 与 `mailer`，共享 `/app/data/store.db`。
-

## 2. 官方 Docker、Git、rsync

先处理旧包，勿混用发行版 `docker-compose` 与官方插件：

```bash
sudo apt-get update
# 仅对新主机或已完成维护评估的主机处理冲突包；不要中断其他容器业务。
# 先查看：dpkg -l | grep -E 'docker.io|docker-compose|containerd|runc'
# 如已安装发行版冲突包，只卸载实际存在且已确认可移除的包，然后继续。
sudo apt-get install -y ca-certificates curl git rsync gnupg dnsutils ufw
sudo install -m 0755 -d /etc/apt/keyrings
sudo curl -fsSL https://download.docker.com/linux/$(. /etc/os-release && printf '%s' "$ID")/gpg -o /etc/apt/keyrings/docker.asc
sudo chmod a+r /etc/apt/keyrings/docker.asc
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/%s %s stable\n' "$(dpkg --print-architecture)" "$(. /etc/os-release && printf '%s' "$ID")" "$(. /etc/os-release && printf '%s' "$VERSION_CODENAME")" | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
sudo systemctl enable --now docker
sudo docker version; sudo docker compose version; git --version; rsync --version | head -1
```

若旧包有依赖冲突，先停用并记录冲突服务；不要保留两套 Compose。`docker` 组等同 root 权限：

```bash
sudo usermod -aG docker "$USER"   # 重新登录后生效
```

## 3. 代码与配置

`/opt` 需要特权；创建后要 `chown` 给部署用户，或全程使用 root：

```bash
sudo mkdir -p /opt/starharbor
sudo chown "$USER":"$USER" /opt/starharbor
git clone --branch main --single-branch https://github.com/bossangs/kaka /opt/starharbor
cd /opt/starharbor/starharbor-store
git status --short
sh scripts/init.sh
umask 077; stat -c '%a %n' .env
```

`init.sh` 用一次性 Python 容器创建权限 `0600` 的 `.env`，不需要宿主机 Python；首次镜像下载和构建需要联网。若 `.env` 已存在会拒绝覆盖，不要删除它重新初始化。下文假设当前账号已能使用 Docker；否则逐条给 Docker 命令加 sudo。

用服务器本地编辑器打开 `.env`，例如 `nano .env`（未装编辑器则先安装），在首次启动前完成：

1. 把 `ADMIN_EMAIL` 的示例邮箱改成自己的管理员邮箱，记录随机生成的 `ADMIN_PASSWORD`；没有通用默认密码。
2. 保留随机的 `APP_SECRET_KEY`，至少 32 字符，不使用聊天里发过的字符串。它不是仅登录用途，而是历史密文的根密钥。
3. 本机试运行保持 `PUBLIC_BASE_URL=http://127.0.0.1:8080`、`HTTP_PORT=8080`、`SESSION_COOKIE_SECURE=false`；正式域名稍后按 HTTPS 步骤改。
4. `DEMO_SEED=false` 保持空店，自己添加商品；仅一次性演示环境可设 true。演示 TEST 卡密没有真实价值，不能当正式商品。
5. 不要把真实 `.env`、密钥、SQLite、卡密 CSV 或备份提交到 Git。不要把完整 `docker compose config`、`env` 输出贴到公开工单；配置校验用 `--quiet`。

至少保持 `BIND_ADDRESS=127.0.0.1`、`MAIL_ENABLED=false`、所有支付开关 false、`SEO_INDEXING_ENABLED=false`、`INDEXNOW_ENABLED=false`。Compose `environment` 覆盖 `env_file`；支付未保存的渠道可兼容环境配置，保存后支付配置以后台数据库值优先；商店名称等运营设置也保存到数据库，**不是全部 `.env`**。管理员首次身份来自启动配置，与后台运营设置不同。邮件、Telegram、SEO 设置由后台加密保存，仅改 `.env` 不会覆盖。

## 4. 启动

```bash
docker compose config --quiet
docker compose up -d --build
docker compose ps
curl -fsS http://127.0.0.1:${HTTP_PORT:-8080}/health
```

前台是 `http://127.0.0.1:8080/`，后台是 `http://127.0.0.1:8080/admin`。远程服务器的 127.0.0.1 只对服务器本机可达；可在自己的电脑用 SSH 隧道 `ssh -L 8080:127.0.0.1:8080 user@server` 后访问本机，或者先配好下文 HTTPS。不要为方便测试直接把后台端口暴露公网。

首次启动自动建表，无需导入 SQL。数据库没有管理员时才使用 `ADMIN_EMAIL`/`ADMIN_PASSWORD` 初始化；改 `.env` 不会重置已有管理员。忘记密码用交互式命令：

```bash
docker compose exec shop flask --app shop reset-admin-password
```

重置命令必须在交互式终端执行，两次隐藏输入，不能用管道、命令行参数传密码。它只针对配置邮箱匹配且角色为 admin 的现有用户，失败不更改密码，不创建管理员或给普通用户提权。新密码需至少 12 字符且同时包含大小写字母和数字，首尾不得有空白；登录按原始密码精确匹配。成功后旧密码和旧会话失效，需要重新登录。若启动提示管理员邮箱不匹配，先恢复正确的 `ADMIN_EMAIL`，不要删除库绕过。

登录后台后先保存商店名称/介绍，再新建分类和商品，确认售价、交付方式、上架状态；自动交付商品要导入自己的可用卡密，手动商品需要实际履约能力。

后台通知必须保存完整 SMTP 字段并授权测试。存在 `business_config` 时旧 `mailer.process_batch` 会直接 return waiting，不发送旧队列；新发送器由 Gunicorn 内部启动。不要把“字段齐全”当成已发信。`APP_SECRET_KEY` 必须与数据库一起备份，丢失会使历史密文不可读。

## 5. Caddy、DNS、TLS

应用只监听本机：`PUBLIC_BASE_URL=https://shop.example.com`、`SESSION_COOKIE_SECURE=true`、`BIND_ADDRESS=127.0.0.1`。先在 DNS 服务商将 A 指向新服务器公网 IPv4；只有配置可用 IPv6 时才添加 AAAA，删除错误或旧 AAAA。等待解析生效，云厂商安全组同样需允许 80/443。

下例是单站点专用服务器配置。已有 Caddy 站点的主机请先备份配置，再把新站块合并，不要直接覆盖其他业务。使用系统自带防火墙前先检查现有规则；SSH 若不是 22 端口，必须先放行实际 SSH 端口，保持第二个 SSH 会话验证，避免锁住自己：

```bash
# 按实际 SSH 端口修改，以下只适用标准 OpenSSH/22。
sudo ufw allow OpenSSH
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw status verbose
# 新主机确认 SSH 规则正确后才启用；已有防火墙不要盲目覆盖规则。
sudo ufw enable
sudo apt-get update
sudo apt-get install -y debian-keyring debian-archive-keyring apt-transport-https curl
a="https://dl.cloudsmith.io/public/caddy/stable/gpg.key"; curl -1sLf "$a" | sudo gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
curl -1sLf https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt | sudo tee /etc/apt/sources.list.d/caddy-stable.list
sudo apt-get update && sudo apt-get install -y caddy
sudo tee /etc/caddy/Caddyfile >/dev/null <<'CADDY'
shop.example.com {
    reverse_proxy 127.0.0.1:8080
}
CADDY
sudo caddy validate --config /etc/caddy/Caddyfile
sudo systemctl enable --now caddy
sudo systemctl reload caddy
systemctl --no-pager --full status caddy
curl -fsSI https://shop.example.com/health
sudo ufw status verbose
dig +short A shop.example.com; dig +short AAAA shop.example.com
```

用本地编辑器保存 HTTPS 的 `.env` 值后执行 `docker compose up -d --force-recreate`，仅 restart 不会加载新容器环境。HTTPS 基址会强制 Secure Cookie，不要用 HTTP 访问该登录态。Caddy 自动获取/续期证书；可看 `sudo journalctl -u caddy --since=-30min --no-pager` 排查 DNS、端口和 ACME 错误。

Nginx 不是把片段复制过去：必须实际安装、用 certbot/ACME 获取证书、配置证书路径、`nginx -t`、启用并验证续期。切域名还要同步 DNS、TLS、支付官方回调和邮件链接。


**反向代理与真实访客 IP**：经 Caddy/Nginx 访问时，在 `.env` 设置 `TRUSTED_PROXY_HOPS=1` 并重建容器，登录、下单、查单等按 IP 限流才会按真实访客计算（否则所有访客共享代理 IP 的额度，高峰期会互相影响）。应用端口直接暴露公网时保持 `0`，以免伪造 `X-Forwarded-For` 绕过限流。

## 6. 验收

上线前保持支付、邮件、Telegram、SEO 关闭并完成测试流程；不要 `BIND_ADDRESS=0.0.0.0` 或 `docker compose down -v`。检查 `docker compose ps`、health、shop/mailer 日志、磁盘和证书。任何升级、迁移、域名或密钥变更先做一致性备份。


## 7. 完整上线验收清单

- [ ] `.env` 权限 600，`APP_SECRET_KEY` 已与数据库配套备份，未上传配置和凭据。
- [ ] `shop` 健康、`mailer` 兼容容器正常，health 200，容器非 root；日志无持续报错。
- [ ] 管理员登录与退出正常，游客/普通用户不能访问后台接口，忘密可走交互式 CLI。
- [ ] 分类、商品、库存、价格、上架及交付方式正确；测试只在隔离数据库使用 TEST 数据或零元流程。
- [ ] 。
- [ ] 支付、邮件、Telegram、SEO/IndexNow 仍默认关闭，启用真实服务前完成自己的凭据、回调和重试联调。
- [ ] 域名、A/AAAA、HTTPS、Cookie、反向代理、支付回调、邮件链接与 PUBLIC_BASE_URL 一致。
- [ ] 已实测备份、校验、恢复与回滚，不把“容器能启动”当作数据验收完成。

后续操作：[备份/恢复/更新/排错](OPERATIONS.md)、[迁移搬家](MIGRATION.md)、[后台配置](BACKEND-CONFIG.md)。
