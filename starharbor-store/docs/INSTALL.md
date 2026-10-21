# Docker 安装与管理

## 只安装 Docker 就能运行

安装 Docker Engine 与 Compose V2，验证 `docker version`、`docker compose version`。推荐 Linux 服务器 2 核 / 2GB 以上，磁盘至少留 2GB；这是小型单店配置。

```bash
unzip starharbor-store-docker.zip
cd starharbor-store
sh scripts/init.sh
docker compose up -d --build
docker compose ps
```

初始化脚本用 Docker 中的 Python 生成 `.env`，不要求宿主机装 Python/Node。脚本中的工具镜像必须已能被 Docker 拉取；若未在本地，Docker 会先下载镜像，运行阶段禁用网络。Windows Docker Desktop 可在 WSL 终端运行上面命令，或直接运行：

```powershell
docker run --rm --network none -v "${PWD}:/setup" -w /setup python:3.12.12-slim-bookworm python scripts/init.py
docker compose up -d --build
```

如果本机已经有 Python 3，也可以使用 `python3 scripts/init.py`，效果相同。初始化工具不会覆盖现有 `.env`。

## 第一次管理后台初始化

第一次容器启动会创建 SQLite 表和管理员。前台 `http://127.0.0.1:8080/`，后台 `http://127.0.0.1:8080/admin`，健康检查 `/health`。

在本机文本编辑器打开 `.env`，读取 `ADMIN_EMAIL` 和 `ADMIN_PASSWORD`，使用该邮箱和随机密码登录后台。安装前可自行修改邮箱；密码应至少 12 位并包含大小写字母和数字。`APP_SECRET_KEY` 是应用签名密钥，不能用弱值或空值。

没有统一默认密码，也没有安装后公开的「一键管理员」接口。重复启动不会覆盖已存在管理员的密码。保留好 `.env`，备份时也要备份它；不要提交 GitHub。

## 演示与正式数据分开

默认 `DEMO_SEED=false`，新安装为干净商城，支付全部禁用。想体验原创示例商品时，在第一次启动前设置 `DEMO_SEED=true`。示例不含有效商品、真实卡密或商户凭据。正式使用应保留 false，并从后台添加自己的分类、商品和卡密。

测试脚本使用独立临时 SQLite，不会给正式数据库插入模拟支付记录。提供的截图来自本地测试实例，不代表已经部署线上商城。

## 后台的日常操作

先创建分类，再创建商品。自动卡密商品在卡密库存中逐行导入，每行一条，系统去重并按未使用库存计数；手工商品填写可售库存。售价使用 CNY，后台可以输入元，但服务端最终只存整数分。

订单创建时预留库存，超时或取消后释放；未付款订单不得发货。付款成功后自动商品分配卡密，手工商品由管理员在订单中填交付内容。混合订单分别记录两类交付，全部完成后才显示已完成。用户在订单中查看交付记录，游客凭订单号、邮箱与查询密码授权查单。

在站点设置修改商店名称与介绍。支付页展示各渠道是否启用、缺少哪些环境变量；商户私钥不在前端保存，按支付文档填写服务器 `.env` 后执行 `docker compose up -d --force-recreate` 使新环境生效。

## 对外访问与 HTTPS

默认绑定 `127.0.0.1:8080`，本机外无法访问，这是有意的安全默认值。推荐使用自己的 Nginx/Caddy 终止 HTTPS 后反代到该地址，不需要把数据库端口暴露公网。

正式域名设置 `PUBLIC_BASE_URL=https://shop.example.com`，同时设 `SESSION_COOKIE_SECURE=true`。回调地址由这个可信配置生成，不使用访客 Host。证书、DNS和反代需要部署方自行配置；本次项目包不改任何现有站点。

临时局域网测试可以改 `BIND_ADDRESS=0.0.0.0`，但应限制防火墙来源；不要用裸 HTTP 公开生产后台。变更配置后 `docker compose up -d --force-recreate`。

## 持久化、重启与备份

应用非 root 运行，数据库位于命名卷 `starharbor_shop-data` 内。`docker compose restart` 重启，`docker compose down` 停站但保留数据；**`docker compose down -v` 会删除数据，不要用于普通重启**。

```bash
bash scripts/backup.sh
```

备份工具会短暂停站，创建 `.env` 和完整数据库卷的一致性备份，再恢复服务。备份目录 `backups/时间/` 含敏感数据，不能上传公开仓库。恢复先在空实例创建卷，再停服务，将 `shop-data.tgz` 解压到对应卷并恢复 `.env`，文件所有者应为 UID/GID 10001；不要将备份覆盖到正在收单的数据库。升级前必须先备份，并在测试实例检查兼容性。

## 常见问题

`docker compose config --quiet` 可检查缺少的必填变量；不要公开完整 `docker compose config` 输出，它可能展开密钥。`docker compose logs --tail=100 shop` 查看启动错误，`docker compose ps` 查看健康检查。

如果 8080 已占用，在 `.env` 改 `HTTP_PORT=18080`，并同步 `PUBLIC_BASE_URL=http://127.0.0.1:18080`。权限问题不要使用 `chmod 777`：命名卷初次创建应由镜像内 UID 10001 目录初始化；恢复备份后按上文修正所有权。

已增加发货SMTP邮件通知，但当前仍没有注册邮箱验证功能；注册登录以邮箱作为账号，不要将它误当作已验证邮箱。真实业务上线前需复核售后条款、敏感数据保留策略、业务合规和支付商户授权范围。

## 忘记管理员密码

有服务器终端权限时运行 `docker compose exec shop flask --app shop reset-admin-password`，在交互提示中输入并确认新强密码；不要把密码作为命令行参数传入。已存在管理员不会因改 `.env` 而自动重置。应用密钥 `APP_SECRET_KEY` 同时用于加密卡密、交付记录与 API Secret，已有业务数据后不能随意更换；更换前必须设计密钥迁移并保留完整备份。

## 邮件通知升级

新版Compose会运行shop和mailer两个容器。原安装保留`.env`、APP_SECRET_KEY与原数据卷，先备份再替换代码，补充`mail.env.example`需要的字段后`docker compose up -d --build`。启动会自动创建通知队列表，不清空历史数据。默认不补发旧交付；详细配置见[邮件通知](EMAIL.md)。
