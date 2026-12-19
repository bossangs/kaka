# 迁移搬家：新服务器、新目录、新域名

目标是把代码、数据库、卡密、余额、充值记录、后台设置及密钥一起搬走，而不是只复制网页。以下 `/opt/starharbor`、`shop.example.com`、`user@target` 都是占位符。命令分为**旧服务器**和**新服务器**执行，不要把两端的变量混用。

## 0. 推荐方式：后台「系统管理 / 搬家」面板

v2.0 起，超级管理员（`.env` 中 `ADMIN_EMAIL` 对应的管理员）可以在后台「系统管理 / 搬家」完成大部分搬家工作，命令行步骤（第 1–8 节）保留为备用方案。

**一键备份**：生成 SQLite 一致性快照（backup API，不停机）+ `data/uploads/`（如有）+ 清单 `manifest.json`（格式、版本、每个文件 sha256、根密钥指纹）。可选备份密码：密码经 scrypt 派生后用 Fernet 加密为 `.shbk`，未设密码为 `.zip`。备份保存在数据卷 `backups/`（不在 static 目录，无法被公开访问）；下载需管理员会话 + 5 分钟一次性链接。可设置自动备份间隔与保留份数。

**一键恢复**：浏览器按 512 KB 分块上传（可断点续传），服务端校验整包 sha256、格式与版本、清单内每个文件的 sha256、数据库 `integrity_check`，并确认备份里存在当前 `ADMIN_EMAIL` 管理员；通过后**先自动备份当前数据**，再用 backup API 覆盖数据库、自动补齐新版本表结构，最后清除会话要求重新登录。

> 支付、通知、SEO、上游凭据等后台配置在数据库里用 `APP_SECRET_KEY` 加密。新服务器必须沿用旧 `.env` 中相同的 `APP_SECRET_KEY` 和 `ADMIN_EMAIL`；面板会对比根密钥指纹，不一致时提示这些配置需要重新填写。

**换域名**：输入新地址 → 「连通性自检」请求 `新地址/health` → 保存后覆盖 `PUBLIC_BASE_URL`（存于数据库，可一键恢复使用 `.env` 值）。sitemap、canonical、JSON-LD 与支付异步通知地址立即使用新域名；面板同时列出需要人工更新的位置：支付宝/微信/易支付/BEpusdt 授权域名与回调白名单、PayPal Webhook、下游对接商户的货源地址、上游的 IP 白名单、站长平台与反向代理证书。

**迁移向导**：显示版本、数据库与备份占用、磁盘剩余、各表行数、健康检查，以及新服务器安装命令：

```bash
curl -fsSL https://get.docker.com | sh
cd /opt/starharbor-store          # 解压源码包后进入目录
# 复制旧服务器的 .env（保留 APP_SECRET_KEY 与 ADMIN_EMAIL）
chmod 600 .env
docker compose up -d --build
curl -fsS http://127.0.0.1:8080/health
```

然后：旧站「立即备份」并下载 → 新站用 `ADMIN_EMAIL` 登录 →「一键恢复」上传 → 重新登录核对 → DNS 指向新服务器并配置证书 →「换域名」自检保存 → 按清单通知支付商户与上下游。

所有面板写操作都需要二次确认并写入审计日志（`system.*`）。

## 1. 迁移前准备

先读 [安装指南](INSTALL.md)，给新服务器装好 Docker Engine、Compose V2、Git、rsync。准备足够磁盘、SSH 和域名管理权限；提前降低 DNS TTL。不要把正在使用的数据库或 `.env` 发到 GitHub。

本项目只支持单套应用写入 SQLite，不支持两台服务器双活。最终备份以后旧站必须保持停机，直到确定切换或回滚。停机窗口内反代/WAF 返回维护状态，拒绝新订单、后台修改和支付回调；通知发送器也要停止。支付平台回调往往会重试，应记录未完成支付，切换后人工核对，不要假定平台能暂停重试。

必须保留原 `APP_SECRET_KEY`，它保护历史卡密、交付内容和 API/业务秘密。迁移时**不要运行 init 脚本生成新的 `.env`**。先迁移同一个代码提交，成功后再另开升级窗口；不要把搬家、升级与密钥轮换混成一次操作。

## 2. 旧服务器：找对实际卷并停止写入

以下在有 Docker 权限的 Bash 中逐段执行。`set -eu` 遇错退出；若终端被关闭，重新设置变量。所有备份路径由执行者自行选择。

```bash
set -eu
cd /opt/starharbor/starharbor-store
umask 077
SOURCE_COMMIT=$(git rev-parse HEAD)
git status --short
docker compose config --quiet
SHOP=$(docker compose ps -a -q shop)
MAILER=$(docker compose ps -a -q mailer)
test -n "$SHOP"; test -n "$MAILER"
VOLUME=$(docker inspect -f '{{range .Mounts}}{{if and (eq .Destination "/app/data") (eq .Type "volume")}}{{.Name}}{{end}}{{end}}' "$SHOP")
MAIL_VOLUME=$(docker inspect -f '{{range .Mounts}}{{if and (eq .Destination "/app/data") (eq .Type "volume")}}{{.Name}}{{end}}{{end}}' "$MAILER")
test -n "$VOLUME"; test "$VOLUME" = "$MAIL_VOLUME"
docker volume inspect "$VOLUME" >/dev/null
for c in "$SHOP" "$MAILER"; do
  docker inspect -f '{{.Name}} {{range .Mounts}}{{println .Type .Name .Destination}}{{end}}' "$c"
done
docker pull alpine:3.22
docker pull python:3.12.12-slim-bookworm
# 此时先在反代切维护模式，再停止两服务。
docker compose stop mailer shop
test "$(docker inspect -f '{{.State.Running}}' "$SHOP")" = false
test "$(docker inspect -f '{{.State.Running}}' "$MAILER")" = false
```

不要猜卷名，也不要在源端先执行 `compose create` 导致容器被重建。上例只接受命名卷；如果 `/app/data` 是 bind mount，必须由管理员按真实挂载目录做同等停写备份，不要继续套用命名卷命令。若自定义配置有其他卷、上传文件或代理证书存储，也要逐一记录并备份。本版官方 Compose 只有一个共享数据卷。

## 3. 旧服务器：完整快照与校验

备份目录放在自己可写且不在 Git 内的位置。`umask 077` 限制访问，备份包含秘密，不可公开。

```bash
STAMP=$(date +%Y%m%d-%H%M%S)
DEST="$HOME/starharbor-migration-$STAMP"
mkdir -p "$DEST/volumes"
cp .env "$DEST/env.backup"
chmod 600 "$DEST/env.backup"
printf '%s\n' "$SOURCE_COMMIT" > "$DEST/SOURCE_COMMIT"
docker compose config > "$DEST/compose.config.txt"
cp compose.yaml "$DEST/compose.yaml.reference"
# 如有 compose.override.yaml 等自定义文件，也复制到备份，目标端需审阅后恢复。
docker inspect "$SHOP" > "$DEST/shop.inspect.json"
docker inspect "$MAILER" > "$DEST/mailer.inspect.json"
docker run --rm --network none -v "$VOLUME:/source:ro" -v "$DEST/volumes:/backup" alpine:3.22 \
  sh -c 'cd /source && tar czf /backup/app-data.tgz .'
cp scripts/verify_data.py "$DEST/verify_data.py"
docker run --rm --network none -v "$VOLUME:/data:ro" -v "$DEST/verify_data.py:/verify.py:ro" \
  python:3.12.12-slim-bookworm python /verify.py /data > "$DEST/source-report.json"
(cd "$DEST" && sha256sum env.backup SOURCE_COMMIT compose.config.txt compose.yaml.reference \
  shop.inspect.json mailer.inspect.json volumes/app-data.tgz verify_data.py source-report.json > SHA256SUMS)
(cd "$DEST" && sha256sum -c SHA256SUMS)
```

`verify_data.py` 把 db 及存在的 WAL/SHM 复制到可写临时目录，严格检查 SQLite 完整性与外键；再输出所有业务表的计数与行摘要、schema 摘要、库存、已付订单金额、可用卡密、余额及流水汇总，不输出用户/卡密原文。它只适用于已停止写入的库，不会初始化应用。报告仍属私密元数据。数据库大时全表摘要需要额外内存，须在副本预演。

如果有其他卷，用不同文件名逐一归档并在 `SHA256SUMS` 中加入**相对路径**。不要只复制 `store.db` 而丢掉可能尚有内容的 WAL。不要用会自动重启服务的日常 `backup.sh` 替代这次最终冻结快照。

## 4. 安全传输

在旧服务器通过已授权的 SSH 通道传输，先确认目标主机指纹。下面 `user` 是部署账号，不是应用管理员：

```bash
rsync -a --protect-args "$DEST/" user@target:starharbor-migration-TIMESTAMP/
```

把 `TIMESTAMP` 替换为本次目录后缀。SSH 密码不写进命令；优先使用受控 SSH 密钥。目标端校验失败必须重新传输，不能跳过。文件留存应加密，并保存到另一故障域。

## 5. 新服务器：先恢复配置，只创建容器不启动

在新服务器重新设置 `DEST`。先克隆同一仓库并 checkout 备份记录的提交；若代码有未提交的私有改动，必须提前审阅并另外安全归档，不能假定 Git 能恢复它们。

```bash
set -eu
umask 077
DEST="$HOME/starharbor-migration-TIMESTAMP"
(cd "$DEST" && sha256sum -c SHA256SUMS)
sudo mkdir -p /opt/starharbor
sudo chown "$USER":"$USER" /opt/starharbor
git clone https://github.com/bossangs/kaka.git /opt/starharbor
cd /opt/starharbor/starharbor-store
SOURCE_COMMIT=$(cat "$DEST/SOURCE_COMMIT")
git checkout --detach "$SOURCE_COMMIT"
install -m 600 "$DEST/env.backup" .env
# 审阅并恢复自己原有的 Compose 覆盖文件；不要直接把展开密钥的 compose.config.txt 当公开配置。
docker compose config --quiet
docker compose build
docker compose create
TARGET_SHOP=$(docker compose ps -a -q shop)
test -n "$TARGET_SHOP"
TARGET_VOLUME=$(docker inspect -f '{{range .Mounts}}{{if and (eq .Destination "/app/data") (eq .Type "volume")}}{{.Name}}{{end}}{{end}}' "$TARGET_SHOP")
test -n "$TARGET_VOLUME"
docker run --rm --network none -v "$TARGET_VOLUME:/data:ro" alpine:3.22 \
  sh -ec 'test -z "$(ls -A /data)" || { echo "目标卷非空，拒绝恢复" >&2; exit 1; }'
```

`create` 不执行程序；`ps -a` 才能找到尚未运行的容器。必须在启动前恢复，不能先跑 `up` 生成空库。目标卷非空就停止，选择另外一个已确认的空卷，不要覆盖未知数据，更不能随手 `down -v`。

## 6. 新服务器：恢复、对比、验证

```bash
docker run --rm --network none -v "$TARGET_VOLUME:/target" -v "$DEST/volumes:/backup:ro" alpine:3.22 \
  sh -ec 'cd /target; test -z "$(ls -A .)"; tar xzf /backup/app-data.tgz; chown -R 10001:10001 .'
docker run --rm --network none -v "$TARGET_VOLUME:/data:ro" -v "$DEST/verify_data.py:/verify.py:ro" \
  python:3.12.12-slim-bookworm python /verify.py /data > "$DEST/target-report.json"
diff -u "$DEST/source-report.json" "$DEST/target-report.json"
docker run --rm --network none -v "$TARGET_VOLUME:/data:ro" alpine:3.22 \
  stat -c '%u:%g %n' /data /data/store.db
```

两个报告必须完全一致，校验工具必须正常退出。所有表摘要包括余额、充值卡、付款和交付记录，比仅比较行数更严格。差异未解释前不得启动或切换。归属应为 `10001:10001`，不要 `chmod 777`。

若换域名，此时用本地编辑器改目标 `.env` 的 `PUBLIC_BASE_URL=https://shop.example.com`，保留根密钥与原管理员配置。按照 [安装指南的 HTTPS 步骤](INSTALL.md#5-caddydnstls) 配置新反代、证书及 DNS，保持维护限制。再启动：

```bash
docker compose up -d --no-build
docker compose ps
curl -fsS http://127.0.0.1:8080/health
docker compose logs --tail=100 shop mailer
```

若使用自定义端口，替换 8080。新通知发送器随 shop 启动，原已启用渠道的待发送任务可能继续运行，维护代理不会阻止出站通知；启动前应确认队列和收件人，不要同时启动旧站。先在不开放公网的网络/访问控制下核对后台登录、历史商品、库存、订单、卡密解密、余额流水和渠道状态，不能仅凭 health 成功判断完成。

## 7. DNS、域名、TLS 和回调切换

1. 确认 A 及 AAAA 都正确，不用旧 IPv6 把部分访问引回旧站；检查安全组/防火墙与 80、443。
2. 新反代 HTTPS 证书生效，验证 `https://shop.example.com/health`；应用端口继续仅绑定本机。环境变更用 `docker compose up -d --force-recreate` 生效。
3. 修改支付平台配置的回调地址、API 客户端基址及外部访问白名单。迁移前已创建支付单可能保存旧回调，需保留受控转发或按平台规则重新配置/人工对账，不能假定改 `.env` 会改写历史支付请求。
4. 更换域名后用户通常需重新登录；历史邮件中的旧链接不会自动改变，需要保留受控旧域名跳转。不要将旧站已停止的支付回调草率重定向为 GET 页面。
5. 先确认旧 `shop`、`mailer` 仍停止，再放开新站流量。观察错误日志、未付订单、回调重试、库存和通知，确保只有一个业务写入者。

## 8. 搬家失败怎样回滚

若新站尚未接收任何写入，可保持新站停止，验证旧站原卷与配置，恢复旧反代/DNS/回调，再只启动旧站。若新站已接收订单、支付或发货，必须先冻结新站并保存新卷快照、订单/支付/交付清单和日志，人工对账后决定数据如何合并或补录。

绝不能直接用迁移前备份覆盖已经有新交易的库，否则会丢单或重复发货。恢复快照必须用相同代码提交、空目标卷、配套 `.env`，按上述校验重做。数据库不保证支持向旧版本反向迁移；升级后回退需要升级前的同版本完整备份，并明确处理新增交易。详细日常操作见 [运维手册](OPERATIONS.md)。
