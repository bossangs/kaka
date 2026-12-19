# 星屿 STARHARBOR · 原创数字商品商城

一个可以用 Docker Compose 运行的完整小型自营商城：原创用户前台、商城后端、独立管理后台、自有业务签名 API，以及支付宝、微信支付、PayPal、BEpusdt USDT-TRC20 配置和回调验签。

**只参考功能，不复制站点。** 本项目从零实现，没有把 Dujiao-Next 源码或主题打包交付。深海蓝、薄荷绿、暖白的页面视觉、前后台操作流程、Flask/SQLite 后端与接口均独立编写。两个参考链接只用于理解分类、查单和交付体验。详见 [原创设计说明](docs/DESIGN.md)。

## 服务器一键安装

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/bossangs/kaka/main/starharbor-store/scripts/install.sh)
```

输入域名和管理员邮箱，自动装 Docker、Caddy、HTTPS 并启动，详见 [安装文档](docs/INSTALL.md)。

## 先在本机运行

只需 Docker Engine + Compose V2，建议至少 2 核 / 2GB 内存。首次构建需联网下载基础镜像与容器内的 Python 依赖，不要求宿主机安装 Python、Node.js 或数据库。

```bash
git clone --branch main https://github.com/bossangs/kaka.git
cd kaka/starharbor-store
sh scripts/init.sh
docker compose up -d --build
docker compose ps
```

前台：<http://127.0.0.1:8080/>；管理后台：<http://127.0.0.1:8080/admin>。首次管理员邮箱与随机密码在本机 `.env` 中，没有通用默认密码。后台首次初始化自动创建数据库和管理员，无需手工导入 SQL。

默认只绑定本机；这是公开源码，不包含任何线上配置或业务数据。要体验示例商品，把 `.env` 的 `DEMO_SEED=false` 改为 `true` 后启动；正式运营保持 `false`，自己添加商品。演示卡密都是 TEST 字符串，没有真实商品价值。

## 包含哪些功能

| 前台与用户 | 管理与运营 | 后端与开放接口 |
| --- | --- | --- |
| 商品分类、搜索与详情 | 商品/分类新增编辑与下架 | SQLite 持久化，事务库存预留 |
| 购物车与多商品订单 | 卡密逐行批量导入、去重 | 订单超时释放库存 |
| 游客邮箱与密码查单 | 订单列表、状态筛选与详情 | 服务端计算金额，整数分计价 |
| 注册登录、个人订单 | 付款后手工发货与交付记录 | 支付回调验签、金额币种核对、幂等 |
| 自动卡密与手工交付展示 | 营业统计与低库存提示 | HMAC 签名 API、时间窗和 nonce 防重放 |
| 支付渠道选择与订单交付 | 商店名称、介绍与支付配置状态 | API key 管理、订单幂等与归属隔离 |
| 可索引的商品与分类独立页 | SEO 元数据、canonical 与搜索推送预览 | sitemap、robots、JSON-LD、默认关闭的 IndexNow |
| 自有网站销售同一批商品 | 按来源网站识别订单、用户列表和 CSV 导出 | 通用 HTTP/cURL 与 Python 对接示例、模块化后端便于后续扩展 |

支付商户密钥可由管理员在后台保存，加密存入数据库；服务器环境变量兼容旧配置。后台配置保存后优先使用，详见 [后台配置](docs/BACKEND-CONFIG.md)。仓库只含空白配置模板。没有凭据时支付禁用，**不会显示假支付成功，也不会进行真实交易**。支付适配和验签代码可配置使用，但真实收款仍必须由商户在自己的测试环境完成联调。USDT 对接的是单独维护的 BEpusdt HTTP 网关，不捆绑其 GPL 源码，不运行区块扫描器，不保管链上私钥。

## 文档与测试

- [安装、首次初始化与日常维护](docs/INSTALL.md)
- [备份恢复、更新与回滚](docs/OPERATIONS.md)
- [新服务器、新域名迁移搬家（详细流程）](docs/MIGRATION.md)
- [后台业务配置与安全边界](docs/BACKEND-CONFIG.md)
- [会员钱包、充值卡与余额结账](docs/BACKEND-CONFIG.md#钱包与充值)
- [自有业务 API 与 Python 示例](docs/API.md)
- [支付宝、微信、PayPal 接入与回调流程](docs/PAYMENTS.md)
- [BEpusdt USDT-TRC20 配置与协议边界](docs/BEPUSDT.md)
- [SEO、搜索推送与默认关闭规则](docs/SEO.md)
- [模块划分与后续扩展指南](docs/EXTENDING.md)
- [实际测试结果与未测边界](docs/TEST-RESULTS.md)

测试运行：

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt pytest==8.4.2
.venv/bin/python -m pytest -q
```

本目录是完整源码与安装文件，不包含预构建 Docker 镜像、真实订单数据库、商户凭证或 `.env`。源代码按 MIT 许可提供。小型单店系统，不包含多商户、自动退款打款、物流计费及高可用集群；上线前请配置 HTTPS、备份、商户凭据并完成安全与业务验收。

## 手机端

前台和后台已做响应式窄屏适配：前台折叠菜单、单列商品与手机查单；后台折叠侧栏、双列统计卡和容器内可滚动表格。窄屏布局应在自己的隔离环境重新验收；仓库不发布历史浏览器截图或带环境信息的测试产物。



## 买家发货邮件

自动卡密和手工发货完成后可异步邮件通知订单买家，包括来自本店签名 API 的订单。当前通知队列由商城 Gunicorn worker 内的发送器处理，Compose 中 mailer 是旧版兼容服务；邮件失败不撤销发货。默认关闭、SMTP凭据空白、默认不在邮件里附卡密，只提示买家凭原查单信息查看。配置、升级、投递状态及隐私边界见 [邮件通知说明](docs/EMAIL.md)。

## 当前新增功能与限制

已包含认证修复（密码精确匹配、注册首尾空白拒绝、密码重置后的旧会话失效）、后台业务配置、会员余额和流水、人工充值审核、充值卡与余额结账。安全密码重置通过交互式 CLI 完成，详见安装指南。公开版仅把专用管理员邮箱改为读取 `ADMIN_EMAIL`，不包含线上身份。

支付、邮件、Telegram、SEO 与 IndexNow 默认关闭；启用前必须自行完成真实服务联调。


## v2.0 新增

- 前后台改版：深海蓝 / 薄荷绿 / 暖白，手机优先（底部标签栏、底部弹出详情与结账、购物车本地保存）。
- 商品与分类可自定义链接地址（slug），旧链接 301 跳转。
- 上下游对接：对接商户（下游分销，兼容异次元 / 萌次元 / 独角数卡）与上游站点（从星屿 / 异次元 / 萌次元 / 独角数卡进货），见 `docs/API.md`。
- 易支付（EPay）渠道；钱包与对接商户预存款可用全部在线渠道充值，见 `docs/PAYMENTS.md`。
- 后台「系统管理 / 搬家」：一键备份/恢复、换域名、迁移向导，见 `docs/MIGRATION.md`。
- 反向代理部署请设置 `TRUSTED_PROXY_HOPS=1`，见 `docs/INSTALL.md`。
