# 外部网站 API

这是你自营商城的统一商品和订单接口，用来让你自己的其他网站接入同一份商品目录、库存与订单系统，不是多商家入驻平台。内网和公网的自有网站使用同一套 HMAC 认证读取商品、创建/查询订单和获取付款入口；建议每个自有网站创建一把独立 API key：网站 A 下单后只查询自己的订单，管理员在商城后台统一查看和发货；需要共享订单可由同一可信后端使用同一把 key，而不是向浏览器分发 Secret。

## 内网与公网部署边界

内网网站和公网网站在 API 权限上没有另一套“内部接口”：都必须由可信服务器使用本节 HMAC 签名调用，不能把 Secret 放进浏览器。Docker 默认将商城监听在 `127.0.0.1`，同机调用可直接使用 loopback HTTP；内网站若在另一台机器，应通过可信反向代理或明确的局域网接口发布，并在防火墙中只授权需要的来源，不要默认把后台或 API 暴露到互联网。

私有网络也建议配置 HTTPS。可以使用内网 CA，并让调用服务器通过系统信任库或 `curl --cacert /path/to/internal-ca.pem` 验证；不能用 `-k` 绕过证书校验，也不能把 HMAC 签名当作传输加密的替代品。当前 cURL 助手仅支持 HTTPS 和 loopback HTTP；内网主机之间也建议配 HTTPS。

公网真实支付回调是另一个问题：支付平台/网关仍必须能够访问商城提供的、可验证证书的公网 HTTPS 回调地址。内网站能否访问本 API，不等于支付平台能访问回调；不能因为内网站使用私有地址就声称公网支付回调可用。库存、付款验签、自动发货和人工发货均由主商城统一处理。

## 从后台创建独立凭据

登录管理员后台，在「API 密钥」创建一个具名密钥，例如「自有网站 A」。复制显示一次的 API Key 和 Secret，保存到调用方服务器的环境变量。不要放进浏览器代码、公开仓库或日志；不用时立即撤销。

每把 key 只能读取自己创建的订单，不会获得管理后台权限。API 创建订单与访客前台购买一样，必须支付后才有卡密；没有默认余额、免支付采购或后台自动打款。

## 请求签名

每个请求带四个 Header：`X-Api-Key`、`X-Timestamp`（Unix 秒）、`X-Nonce`（每次不同，建议 32 位十六进制随机串）、`X-Signature`。

签名原文为五行，以换行连接，不增加末尾换行：

```text
HTTP_METHOD
URL_PATH
TIMESTAMP
NONCE
SHA256_实际请求体字节的小写十六进制
```

以 API Secret 为 key 做 HMAC-SHA256，输出小写十六进制作为 `X-Signature`。例如 path 为 `/api/v1/products`，不含 `?category=...`。GET 无请求体时对空字节做 SHA256。签名后发送的 JSON 字节必须保持不变。服务器允许最多 300 秒时差，nonce 持久化去重，重试时必须换 nonce/时间戳并重新签名。

## 可用接口

| 方法与路径 | 用途 |
| --- | --- |
| `GET /api/v1/categories` | 分类列表 |
| `GET /api/v1/products` | 商品、价格和可售库存 |
| `POST /api/v1/orders` | 创建订单，预留库存 |
| `GET /api/v1/orders/{order_no}` | 查询所属订单及支付后交付内容 |
| `POST /api/v1/orders/{order_no}/checkout` | 获取支付宝、微信、PayPal 或 BEpusdt USDT-TRC20 付款入口 |

响应为 `{"ok":true,...}`；错误为 `{"ok":false,"error":"..."}`，同时检查 HTTP 状态码。成功 HTTP 200 不应替代 `ok` 和订单状态检查。

## 创建订单与幂等

```json
{
  "idempotency_key": "my-site-a-20261021-0001",
  "email": "buyer@example.com",
  "lookup_password": "BuyerLookup9Strong",
  "notes": "需要配置服务时提供必要需求，不要传账户密码",
  "items": [{"product_id": 1, "quantity": 1}]
}
```

商品 ID 来自商品接口。金额由服务器按商品价格计算，不能传客户端自定义价格。`idempotency_key` 在本 API key 下必须唯一；网络超时后用同一幂等键安全重试，不要另建单号造成重复订单。不要在不同商品订单中重复使用同一键。

查询订单时，`pending` 表示等待支付，`paid` 表示已支付但还有手工交付，`fulfilled` 表示全部交付完成。`expired/cancelled` 不可继续支付。过期后库存会回收。返回的 `deliveries` 是敏感信息，应用端必须只向实际购买者展示。

支付请求：

```json
{"provider":"alipay"}
```

可选 `alipay`、`wechat`、`paypal`、`bepusdt`（固定 USDT-TRC20），必须已在服务器配置并启用。响应 `checkout` 给出跳转 URL 或二维码内容。`free` 只适用于服务器计算总额恰为 0 的订单，不能将付费订单绕过付款。正式支付以经过验签的通知/服务端捕获为准，不要用浏览器返回页面作为发货依据。

自己的销售网站可以完整销售主商城同一商品：目录取商品 ID → 外站服务器签名下单 → 保留订单号和幂等键 → 获取付款入口并交给买家 → 查询订单状态与交付内容。库存、金额、收款确认、自动卡密与手工发货都由主商城处理，不需要外站复制库存。可直接复用 [HTTP/cURL 销售示例](EXTERNAL-SALES.md)。

## Python 标准库示例

附带 `scripts/api_client.py`，不需要第三方包。把三项参数放在环境变量中，不要把 Secret 写进共享脚本：

```bash
# 先在本机安全设置 SHOP_API_BASE、SHOP_API_KEY、SHOP_API_SECRET
python3 scripts/api_client.py categories
python3 scripts/api_client.py products
python3 scripts/api_client.py create order.json
python3 scripts/api_client.py checkout SH实际订单号 alipay
python3 scripts/api_client.py order SH实际订单号
```

`SHOP_API_BASE` 为 `https://你的商城域名`，不要包含 `/api/v1`。示例会打印查询结果，可能含卡密，只在可信终端使用，不能接入公共 CI 日志。

## 普通用户和管理接口

前台使用 `/api/` 会话接口，写请求从 `GET /api/bootstrap` 获取 `csrf_token` 并放入 `X-CSRF-Token`；不要将管理员 Cookie 借给外部网站。API key 的签名接口与管理会话是两套权限，不混用。项目中的 `SPEC.md` 提供完整内部接口字段，供前后台二次开发参考。

## 错误与重试

| HTTP | 含义与处理 |
| --- | --- |
| 400 | 参数、金额、币种或支付信息不合法，修正后再请求 |
| 401 | API key/签名/时间窗无效，检查服务器时间和凭据，不自动暴力重试 |
| 403 | 不是该网站的订单、无管理员权限或会话 CSRF 无效 |
| 404 | 资源不存在 |
| 409 | 库存不足、nonce 重放、幂等键冲突、订单状态不允许操作或支付创建待核对；读取 error 区分原因 |
| 429 | 操作过于频繁，等待后再试 |
| 502 | 网关通信/捕获结果不确定，先查单和人工对账，不重新生成订单催促买家付款 |
| 503 | 支付未配置或禁用，改用商户已经启用的渠道 |

只有“创建商城订单”的网络失败可以用**相同幂等键、相同订单内容、新时间戳和 nonce**重试。支付创建超时不是安全重开支付的许可：商城保留原 payment_no，避免远端实际上已受理却被再次创建。创建订单已预留库存，不需要外站再扣一次库存；状态查询属于只读操作，可用新 nonce 重新签名后查询。

初版外部站采用主动查询订单，不含向外站发送订单 Webhook 的功能。可在顾客订单页每隔数秒查询自己服务器，由该服务器签名请求主商城；收到 fulfilled 后立即停止轮询。不要让浏览器直接持有商城 API Secret。
