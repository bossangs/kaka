# STARHARBOR 运维手册

目录默认为 `/opt/starharbor/starharbor-store`。生产操作先维护通知和备份，禁止公开 `.env`、SQLite、卡密或完整日志。

## 1. 运行模型与配置

`shop` 与 `mailer` 共享 `/app/data/store.db`，UID/GID `10001` 非 root；SQLite 单写者，不得启动第二套 Compose。支付配置以后台数据库值优先，不是全部 `.env`。通知和 SEO 默认关闭，邮件/Telegram/SEO 设置后台加密保存。存在 `business_config` 时旧 `mailer.process_batch` 直接 return waiting，不发旧队列；新发送器由 Gunicorn 内部启动。完整 SMTP 也必须经授权邮箱测试。

## 2. 日常检查与备份

```bash
cd /opt/starharbor/starharbor-store
docker compose ps; curl -fsS http://127.0.0.1:${HTTP_PORT:-8080}/health
docker compose logs --since=1h --tail=200 shop mailer
bash scripts/backup.sh
(cd backups/TIMESTAMP && sha256sum -c SHA256SUMS)
```

仓库 `scripts/backup.sh` 是**日常**脚本：从 Compose `shop` 实际 Mounts 动态取卷，只接受命名卷、拒绝 bind mount；在备份目录以相对路径生成 `SHA256SUMS`，停服务后退出时自动恢复服务。因此只适合日常短暂停写，**迁移冻结不能用它**，因为备份后自动重启会产生新写入。迁移按 `MIGRATION.md` 手工阻断流量、停止所有服务、做最终快照。

SQLite 检查要将 db 及存在的 `-wal/-shm` 复制到可写临时副本；不能单独 copy db 或直连只读卷。用 `scripts/verify_data.py` 动态统计实际全部表计数、schema/行摘要，严格检查完整性/外键，核对余额及流水汇总。SHA256 始终用相对路径，换目录后在校验目录执行 `sha256sum -c SHA256SUMS`。

## 3. 手工恢复

恢复前冻结流量并停止两服务，先另存当前卷快照，即使当前库已损坏也不要直接删除。准备一套同版本代码和配套 `env.backup`，使用全新、独立的 Compose 项目/空数据卷恢复。完整可执行步骤见 [迁移指南第 5、6 步](MIGRATION.md)，只需把迁移归档 `app-data.tgz` 替换为日常归档 `shop-data.tgz`。

目标已有运行库时不要在原卷叠加解压；保留原卷后改用已确认的新空卷。目标创建、取卷与解压前两次检查为空；有任何错误立即停止。恢复文件归属为 `10001:10001`，原 `APP_SECRET_KEY` 与 `ADMIN_EMAIL` 必须保留。所有报告一致并在维护状态验收后才放流。

日常备份检查可先将归档解压到私有临时目录，再用 `scripts/verify_data.py` 检查副本。以下只读备份，检查目录不在项目 Git 内：

```bash
set -eu
umask 077
BACKUP_DIR="$(pwd)/backups/TIMESTAMP"
CHECK_DIR=$(mktemp -d)
(cd "$BACKUP_DIR" && sha256sum -c SHA256SUMS)
docker run --rm --network none -v "$BACKUP_DIR:/backup:ro" -v "$CHECK_DIR:/check" alpine:3.22 \
  sh -ec 'cd /check; tar xzf /backup/shop-data.tgz'
docker run --rm --network none -v "$CHECK_DIR:/data:ro" -v "$PWD/scripts/verify_data.py:/verify.py:ro" \
  python:3.12.12-slim-bookworm python /verify.py /data > "$BACKUP_DIR/check-report.json"
# CHECK_DIR 含真实库，按自己的安全留存/销毁规则处理，不要放进 Git。
```

报告中的 `integrity_check`、`foreign_key_check` 必须为 `ok`。有迁移前报告时，再 `diff -u` 对比。只有行数相同并不能证明金额、卡密及订单内容完整，要同时比较全表摘要和钱包汇总。

## 4. 升级窗口与回滚

不能“跑备份脚本后直接升级”：脚本会自动重启，备份后到升级停机间可能有新订单、支付、发货写入。正确顺序是公告维护、反代/WAF 阻断请求与支付回调，停止 `mailer`/`shop`，按 `MIGRATION.md` 手工做最终快照和报告，再升级：

```bash
cd /opt/starharbor/starharbor-store
docker compose stop mailer shop
# 手工最终快照（含 db、存在 WAL/SHM）、相对 SHA256、SQLite 报告
git fetch origin main; git status --short; git rev-parse HEAD
git checkout --detach APPROVED_COMMIT
docker compose config --quiet
docker compose up -d --build --force-recreate
docker compose ps
curl -fsS http://127.0.0.1:${HTTP_PORT:-8080}/health
```

窗口需明确停写、最终快照、升级、双端报告核对、健康检查和放流。失败则冻结新版本，保存新卷/日志，恢复升级前同版本备份到空卷并人工对账；不可将新库直接覆盖旧库。

## 5. DNS/TLS 验收

Caddy 必须实际安装、systemd active、配置 validate、HTTPS 可访问；完整官方 APT 安装、Caddyfile、UFW SSH/80/443 规则和 A/AAAA 检查见 `INSTALL.md`。验收：

```bash
sudo caddy validate --config /etc/caddy/Caddyfile
systemctl is-active caddy; sudo ufw status verbose
dig +short A shop.example.com; dig +short AAAA shop.example.com
curl -fsSI https://shop.example.com/health
```

错误 AAAA 必须先修复。Nginx 方案必须实际 certbot/ACME 获取证书、`nginx -t`、启用并验证续期，不能只留片段。

## 6. 故障清单

不要 `chmod 777`、删除 db/WAL/SHM 或强杀写入容器。确认一个 `shop`、一个 `mailer`、实际 `/app/data` 卷、`10001:10001` 归属及不变的 `APP_SECRET_KEY`。支付以服务端验证事件为准，不以浏览器回跳为证据。

- [ ] health、反代、证书、A/AAAA、UFW 已验证。
- [ ] 备份含 `.env`、所有实际卷、Git/Compose 记录和相对 `SHA256SUMS`。
- [ ] `integrity_check=ok`、`foreign_key_check=ok`，实际表计数及钱包余额/ledger 一致。
- [ ] 升级有维护阻断、手工最终快照、回滚窗口；未用自动重启脚本代替迁移冻结。
- [ ] 旧站已停止收单/发货，无重复 mailer 或第二写者。


## 7. 常见问题逐项排查

### 不能启动、500 或数据库不可写

```bash
docker compose config --quiet
docker compose ps -a
docker compose logs --tail=150 shop mailer
docker system df
df -h
docker compose port shop 8080
```

检查 `.env` 必填字段、至少 32 字符根密钥、合法管理员配置、PUBLIC_BASE_URL 无路径、磁盘余量、实际挂载卷和 uid 10001 权限。不要因报错删除库或生成新根密钥。管理员邮箱已存在但为普通用户会拒绝自动提权，邮箱与已有管理员不符也会拒绝启动，应恢复正确配置。

### 域名 502、HTTPS、登录或 CSRF 异常

先从服务器 `curl -fsS http://127.0.0.1:8080/health` 确认应用，再检查 Caddy upstream、DNS 的 A/AAAA、80/443 和证书；不要先开放应用端口。若自定义端口，替换命令的 8080。确认 PUBLIC_BASE_URL 与访问地址一致；HTTPS Cookie 不能在 HTTP 使用。CSRF 失败先刷新获取新会话令牌，改密码或迁域名后重新登录，不要删除安全校验。

### 管理员密码忘记

```bash
docker compose exec shop flask --app shop reset-admin-password
```

在可信交互终端两次隐藏输入。密码至少 12 字符并含大小写字母与数字，首尾无空白。仅修改 `.env` 中 ADMIN_PASSWORD 不会重置已有用户。成功后旧会话失效；CLI 非交互失败是安全设计，不要把密码放到命令或管道里。

### 支付、邮件、Telegram 或外站不工作

先看后台 enabled/configured/missing 状态，默认关闭不是故障。后台保存的支付配置优先于环境模板，通知及 SEO 在完整应用中由数据库控制；改 `.env` 不等于启用。检查供应商权限、HTTPS、TLS、金额币种和回调；创建结果不确定时先查现有支付单，不能盲目重复创建。没有主动查单调度、自动退款或自动差错补单，需人工对账。

新通知看 shop 的统一队列及日志，旧 mailer 在完整应用中不会发送新队列。超时重试可能重复通知，不代表重复发货。外站出站网络在应用工厂固定关闭，不提供 `.env` 启用入口；自动采购/回调/库存联动尚未实现，导入仍为停用且库存零。详见 [功能边界](WALLET-EXTERNAL.md)。

### 备份脚本权限或镜像下载失败

先确认账号有 Docker 权限，当前目录存在 `.env` 且容器可被 Compose 找到；脚本会在停站前下载 Alpine，离线环境须预先准备镜像并采用手动流程。若以 root 执行，备份目录可能仅 root 可读，校验同样使用 sudo，不要 chmod 777。备份自动重启服务，迁移必须用手工停写流程。

### 回滚时已经有新订单

停止新站并保全快照，按订单、支付记录、发货与钱包流水逐笔核对；不能直接恢复旧备份后宣布成功。旧版本不保证读懂新 schema，必须同版本备份配同版本代码。修复到前进版本有时比丢弃新交易更安全，按核账结果决定。
