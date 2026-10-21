# 后续怎么加功能

星屿采用单容器模块化结构，路由按功能分文件，不是把所有代码堆在一个入口中，也没有通过 `exec` 动态注册源码。以后要加优惠券、通知或更多支付，可以在对应模块补接口、数据迁移与测试。

## 文件怎么找

| 模块 | 负责什么 |
| --- | --- |
| `shop/__init__.py` | 应用工厂、配置与模块组装 |
| `shop/runtime.py` | 数据库、事务、会话权限、HMAC、库存预留释放、错误与安全头 |
| `shop/common.py` | 统一错误、字段校验、时间与哈希工具 |
| `shop/auth.py` | 注册、登录、退出、当前用户 |
| `shop/catalog.py` | 前台/自有网站商品与分类目录 |
| `shop/orders.py` | 下单、查询、取消、自动交付与付款事件事务 |
| `shop/payment_routes.py` | 支付创建、二维码、回调与 PayPal capture |
| `shop/payments.py` | 支付宝、微信、PayPal 及支付适配统一入口 |
| `shop/bepusdt.py` | 独立 BEpusdt / USDT-TRC20 HTTP 协议适配 |
| `shop/admin.py` | 管理员运营、商品分类、卡密、订单、用户、API key、导出 |
| `shop/seo.py` | SEO 页面、sitemap、robots、JSON-LD、IndexNow |
| `shop/schema.sql` | 幂等数据库建表、索引与约束 |
| `static/`、`templates/` | 原创前台、后台样式和实际界面交互 |

## 新增接口时保留哪些约定

各业务模块通过 `register(app, services)` 接收独立应用的共享服务，不要用全局变量替换其他应用的依赖。写入必须使用共享 `transaction()`，需要管理员时调用 `require_admin()`，不要绕过已有 CSRF、订单归属或 API key 校验。新增外部网站接口放在 `/api/v1/`，保留既有 `{ok: true, ...}` 成功和 `{ok: false, error: ...}` 失败格式。

外部网站是你自己的销售站点，不是入驻商户。共享商品与库存但按每站点 API key 记录来源、隔离查单权限；API Secret 只保存在各网站服务器，不下发浏览器。

## 新增支付时的边界

把网关的字段、签名和币种转换留在支付适配器；HTTP 路由只接收标准化事件。付款、订单状态和交付必须放在同一数据库事务中，先验签，再核对支付单、金额、币种、实际渠道标识，最后执行一次交付。浏览器跳转不等于收款成功。

网关创建结果不确定时保留原 `payment_no` 并人工核对，不自动生成新单，避免重复付款或丢失通知。新增渠道需要本地模拟测试，默认关闭，不在测试中使用真实凭据。

## 数据库和规模边界

目前使用 SQLite WAL、`BEGIN IMMEDIATE` 事务和持久卷，适合小型单店、单机运行。表结构变更需新增幂等迁移，保留老数据，不要靠删除数据卷升级。`APP_SECRET_KEY` 还用于加密卡密与 API Secret，迁移时必须保留原密钥或设计重加密流程。

需要大量并发、独立发货 worker、持续网关主动对账或高可用时，可迁移到 PostgreSQL 和持久任务队列；消息必须带幂等标识，不能把事务库存逻辑简单移到无持久内存队列。

## 开发回归

在项目根目录创建虚拟环境，执行 README 的依赖安装和 `python -m pytest -q`。测试用临时数据库生成管理员与 TEST 卡密，不会碰运行中的正式数据。可选的 `python scripts/docker_smoke.py --write-demo` 只接受本机地址及 `DEMO_SEED=true`，会在运行中的 Docker 演示库新增零元测试数据，不得对生产库运行。
