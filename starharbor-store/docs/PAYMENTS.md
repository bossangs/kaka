# STARHARBOR 支付实现说明

> 当前完整应用优先使用后台保存的支付配置；未保存的渠道兼容环境模板，保存后的开关与秘密以后台为准。以下环境字段用于兼容与字段参考，不会覆盖已经保存的数据库配置。详见 [后台配置](BACKEND-CONFIG.md)。

实现位于 `shop/payments.py`，只使用 `requests` 与 `cryptography`，没有复制任何第三方商城源码。所有适配器默认关闭；开关为 `true` 但凭据不全时仍视为不可用并拒绝下单/通知处理。网络请求统一超时，endpoint 必须为 HTTPS（PayPal 仅允许官方生产域名，或显式 `PAYPAL_SANDBOX=true` 的官方 sandbox 域名）；错误不会回显密钥或供应商响应。

## 后端调用契约

- `payment_status()` 返回每个 provider 的 `id/name/enabled/configured/missing`；密钥缺失时 `enabled=false`。
- `create_checkout(provider, payment, order, base_url)` 要求 payment 含 `payment_no/amount_cents/currency`、order 含 `order_no`。`base_url` 必须是配置的 `PUBLIC_BASE_URL`，不可从 Host 推导。返回 `kind`、二维码或 redirect URL，并返回 `provider_order_id`，后端须持久化它用于安全 capture。
- `verify_notification(provider, raw_body, headers, form)` 只信任验签后的异步通知，返回统一事件：`event_id/payment_no/provider_transaction_id/amount_cents/currency/status`。状态仅在真实成功状态时为 `succeeded`，否则为 `ignored`；签名、账户、解密或格式失败抛 `ValueError`。
- `capture_paypal(payment, provider_order_id)` 服务端 capture 且严格检查 COMPLETED、USD、金额和 invoice/custom payment no。
- 后端保存支付记录的 `amount_cents + currency` 并在回调中逐项匹配；同步 return 页面不是支付依据。

## 支付宝

采用 `alipay.trade.precreate` 生成二维码，请求签名 canonical 包含 `sign_type`，异步通知验签按官方规则排除 `sign_type`；回调使用 RSA2（SHA-256 + PKCS#1 v1.5）验签并校验 `app_id`。仅 `TRADE_SUCCESS`、`TRADE_FINISHED` 视为成功；金额由 `Decimal` 转分。官方文档还要求商户异步处理后响应纯文本 `success`，该 HTTP 应答由后端路由负责。

## 微信支付 V3

Native 请求使用商户私钥生成 `WECHATPAY2-SHA256-RSA2048` Authorization。通知验签采用 `Wechatpay-Timestamp/Nonce/Signature`，检查时间窗 300 秒，并使用 `WECHAT_PLATFORM_PUBLIC_KEY`（可填 PEM 文本或文件路径；不自动下载证书）。随后以 APIv3 key 做 AES-256-GCM 解密，核对 `appid/mchid`，仅 `trade_state=SUCCESS` 成功。后端通知路由应对验签成功快速响应 200/204。

## PayPal

服务端 OAuth 2.0 后创建 Orders v2，approval redirect 的 return URL 为前台 `/?payment_no=...`，取消 URL 为 `/?payment_cancelled=1`；capture 必须由服务端根据保存的 `provider_order_id` 完成。PayPal 仅使用 USD。后端全程以 CNY 分保存，调用 `quote("paypal", total_cny_cents)`：`PAYPAL_CNY_PER_USD` 为每美元对应 CNY，使用 `Decimal` 半入（ROUND_HALF_UP），不足 1 美分拒绝。Webhook 使用 PayPal `verify-webhook-signature` 官方接口，网络失败或非 `SUCCESS` 拒绝；只接受 `PAYMENT.CAPTURE.COMPLETED`，并匹配 invoice/custom payment no、金额和币种。

## 易支付（EPay）

后台「设置 → 支付渠道 → 易支付 EPay」填写网关根地址（如 `https://pay.example.com`，自动拼接 `submit.php` / `mapi.php`，只允许公网 http/https）、商户 ID（pid）、商户密钥，并勾选要展示的子方式（支付宝 `alipay`、微信 `wxpay`、QQ 钱包 `qqpay`、云闪付 `bank`、京东 `jdpay`、USDT `usdt`）。每个子方式在结账页单独显示为 `epay_<type>` 渠道。

* 签名：除 `sign`、`sign_type` 和空值外的参数按键名升序拼成 `k=v&k=v`（原值，不 URL 编码），末尾直接拼接商户密钥后 MD5，小写十六进制。
* 下单方式：`submit`（默认）跳转 `submit.php` 收银台；`mapi` 由服务端 POST `mapi.php`，返回 `qrcode` 时展示二维码，返回 `payurl` 时跳转。
* 异步通知：`/api/payments/notify/epay`（GET/POST）。验签、核对 pid、金额与币种、以 `trade_no` 作为事件号去重，`trade_status=TRADE_SUCCESS` 才入账，成功应答纯文本 `success`。重复通知幂等。
* 未与真实易支付平台联调；不同易支付分支的子方式代码可能不同，上线前请用小额订单验证。

## 钱包在线充值与对接商户预存款

登录用户可在「余额钱包 → 在线充值」输入金额，系统生成一张无商品的充值订单，结账页列出全部已启用渠道（支付宝、微信、PayPal、USDT、易支付）；支付回调验签成功后按订单号幂等入账（账本 `recharge`，引用 `topup:<订单ID>`）。充值订单不能用余额支付。对接商户可通过 `POST /api/v1/balance/topup` 走同一流程为预存款充值。

## 测试与联调边界

`tests/test_payments.py` 使用本地生成的 RSA 密钥、RSA 签名、AES-GCM payload 和网络 mock；PayPal mock 不联网，并覆盖失败验签、金额不匹配、时间窗和配置缺失。已实现协议级测试，但**尚未使用真实商户凭据进行生产联调**；上线前应由商户配置正式密钥、官方 HTTPS 回调 URL，并在沙箱/商户测试环境验证完整重试与幂等流程。

## Endpoint 与金额安全

仅允许官方 HTTPS 域名：支付宝 `openapi.alipay.com`/官方沙箱、微信 `api.mch.weixin.qq.com`、PayPal 生产或与 `PAYPAL_SANDBOX` 一致的 `api-m.sandbox.paypal.com`；拒绝 userinfo、非 443 端口和任意 sandbox 子串。支付通知金额必须为有限、非负且最多两位小数；报价汇率同样拒绝 NaN/Inf。

## 在 Docker 中填写配置

先把 `payment.env.example` 中的配置项合并到本机 `.env`，保留原有应用密钥和管理员配置。三种 `*_ENABLED` 默认 false，只启用自己已经签约且有权限使用的渠道。正式回调必须使用 `PUBLIC_BASE_URL=https://自己的商城域名`，证书有效且能从公网访问。

PEM 可使用单引号包裹并用 `\n` 表示换行，例如 `ALIPAY_PRIVATE_KEY='-----BEGIN PRIVATE KEY-----\n此处替换为自己的完整密钥\n-----END PRIVATE KEY-----'`。程序会对 PEM 环境字段还原换行；不要把示例占位文本当作密钥。若使用真实多行值，必须按 Compose env_file 的引号规则保存。平台公钥路径必须指向容器内实际存在的只读挂载文件；默认项目没有挂载任何密钥文件，推荐初次接入使用 PEM 环境变量。

修改后运行 `docker compose up -d --force-recreate`，在后台「设置」查看配置状态；状态只检查字段齐全，不代表密钥正确或已完成商户审核。不要公开 `.env` 或完整 `docker compose config` 输出。

| 渠道 | 需要准备 | 接收通知的公开地址 |
| --- | --- | --- |
| 支付宝 | 已签约当面付/预下单能力的应用、APP_ID、应用 RSA 私钥、支付宝公钥、官方 gateway endpoint | `https://商城域名/api/payments/notify/alipay` |
| 微信支付 | Native 支付权限、APPID、商户号、商户证书序列号、商户私钥、32字节 APIv3 key、当前平台公钥 | `https://商城域名/api/payments/notify/wechat` |
| PayPal | 商业开发者应用 Client ID/Secret、对应环境 Webhook ID、API base、CNY/USD 固定报价汇率 | `https://商城域名/api/payments/notify/paypal` |

支付宝的 `notify_url` 是公共请求参数，参与 RSA2 请求签名；不是放进 `biz_content`。成功响应也按原始 JSON 响应片段强制验签，不能用重新序列化后的 JSON 替代。商户自行检查当面付权限、回调可达和产品类目合规。

微信金额 `amount.total` 原本就是「分」，不可再次乘 100；平台公钥应与当前微信支付通知签名对应，密钥轮换时由商户更新配置并重建容器。本项目不自动下载/更新平台证书。

官方接口地址已内置，无需填写：支付宝正式 `https://openapi.alipay.com/gateway.do` / 新版沙箱 `https://openapi-sandbox.dl.alipaydev.com/gateway.do`（`ALIPAY_SANDBOX` 开关切换），微信支付 `https://api.mch.weixin.qq.com`（自动拼接 `/v3/pay/transactions/native`），PayPal 正式 `https://api-m.paypal.com` / 沙盒 `https://api-m.sandbox.paypal.com`（`PAYPAL_SANDBOX` 开关切换）。`ALIPAY_ENDPOINT`、`WECHAT_ENDPOINT`、`PAYPAL_API_BASE` 仅作可选覆盖（仍只允许官方域名，且须与沙箱开关一致）。所有 notify_url / return_url / Webhook 地址由 `PUBLIC_BASE_URL` 自动生成，后台支付页只读显示并可一键复制。易支付、BEpusdt 各家地址不同，仍需填写网关地址。PayPal 沙箱使用沙箱凭据与沙箱 Webhook ID。Webhook 订阅 `PAYMENT.CAPTURE.COMPLETED`；配置该 Webhook 时记下 ID 填回 `.env`。汇率 `PAYPAL_CNY_PER_USD` 是商户人工配置的固定报价，不是实时汇率，金额按 USD 两位小数计算并保存在支付单，回调按支付单金额核对，不拿当前汇率重算。

## 无真实交易的验收路径

新站支付均禁用，没有凭据时不会访问网关。先用 `DEMO_SEED=true` 的零元自动商品验证「下单→免费结账→卡密」，再用零元人工商品验证「下单→已付待交付→后台手工交付」。这两条只验证商城业务，不证明真实商户已接通。

协议单测会在本地生成临时 RSA 密钥、微信 AES-GCM 通知和模拟 PayPal 官方响应，同时验证错误签名、篡改金额、重复回调和非法 endpoint；没有调用真实支付或搜索引擎提交接口。

## 上线前必须完成的商户验收

在自己的沙箱/商户测试环境逐渠道验证：成功支付、用户取消、重复通知、服务中断后通知重试、金额与币种不符拒绝、手工订单与混合订单交付、密钥轮换，以及订单过期后的晚到账处理。商城以服务端 capture 或已验签异步通知为付款依据，浏览器跳回不能独立触发发货。

付款时效默认 15 分钟。若库存已经因过期/取消释放，晚到的付款不会拿其它订单卡密冒险发货，需要商户根据网关交易号人工核对并处理售后。创建支付的网络结果不确定时也不应反复开新单、重复付款，应先查询本地与商户订单。

当前没有网关主动查单调度、自动退款或差错自动补单；这些是明确的后续扩展点，而不是被隐藏的已完成功能。任何正式收款都应由商户自己的业务验收后启用。
