# 自有业务 API

这是你自营商城的统一商品和订单接口，用来让你自己的其他网站接入同一份商品目录、库存与订单系统，不是多商家入驻平台。内网和公网的自有网站使用同一套 HMAC 认证读取商品、创建/查询订单和获取付款入口；建议每个自有网站创建一把独立 API key：网站 A 下单后只查询自己的订单，管理员在商城后台统一查看和发货；需要共享订单可由同一可信后端使用同一把 key，而不是向浏览器分发 Secret。

## 自有业务部署边界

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
| `POST /api/v1/orders/{order_no}/checkout` | 获取支付宝、微信、PayPal、BEpusdt USDT-TRC20 或易支付（`epay_alipay` 等）付款入口 |
| `GET /api/v1/products/{id}` | 单个商品与实时库存 |
| `GET /api/v1/orders/{order_no}/cards` | 已交付卡密（逐行） |
| `GET /api/v1/balance`、`POST /api/v1/balance/topup` | 对接商户预存款（见下文「上下游对接」） |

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

获授权的自有业务系统可以使用本店商品与订单接口：目录取商品 ID → 业务服务器签名下单 → 保留订单号和幂等键 → 获取付款入口并交给买家 → 查询订单状态与交付内容。库存、金额、收款确认、自动卡密与手工发货都由主商城处理，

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

只有“创建商城订单”的网络失败可以用**相同幂等键、相同订单内容、新时间戳和 nonce**重试。支付创建超时不是安全重开支付的许可：商城保留原 payment_no，避免远端实际上已受理却被再次创建。创建订单已预留库存，创建订单已预留库存；状态查询属于只读操作，可用新 nonce 重新签名后查询。

## 上下游对接（货源 / 分销）

本站既可以作为**上游**向其他站点供货（后台「对接商户」），也可以作为**下游**从其他站点进货（后台「上游站点」）。所有对接共用同一套核心：对接价（统一折扣或单品定价）、可见商品、IP 白名单、预存款余额扣款、幂等防重复与自动发卡。余额不足时拒单，不会产生待付款订单。

### 下游：别的站从本站进货

1. 后台 →「对接商户」→ 新增，选择对方使用的协议，设置统一对接价（零售价百分比）、是否默认开放全部商品与 IP 白名单。凭据只显示一次。
2. 「调余额」为对方预存款；对方也可以用 `POST /api/v1/balance/topup` 自助创建充值单，再用 `POST /api/v1/orders/{order_no}/checkout` 选择任一已启用的支付渠道（支付宝、微信、PayPal、USDT、易支付）付款，到账后自动入余额。
3. 对方按下表填写。网站地址统一填本站根地址（例如 `https://shop.example.com`）。

| 对方系统 | 协议 | 凭据 | 端点 |
| --- | --- | --- | --- |
| 星屿 / 自研程序 | 星屿原生 HMAC | API Key + API Secret | `/api/v1/...` |
| 异次元 acg-faka | 店铺共享兼容 | 商户 ID = `app_id`，商户密钥 = `app_key` | `/shared/authentication/connect`、`/shared/commodity/{items,item,inventory,inventoryState,stock,valuation,trade,query,queryByRequest}` |
| 萌次元 mcy-shop | OpenApi 兼容 | `Api-Id` = `app_id`，签名密钥 = `app_key` | `/plugin/open-api/{connect,items,item,sku/stock,sku/state,amount,trade}` |
| 独角数卡 Dujiao-Next | 上游 API 兼容 | Api Key + Api Secret | `/api/v1/upstream/{ping,categories,products,products/:id,orders,orders/:id}` |

供货范围：人民币、无 SKU 的本地商品。自动卡密商品下单即返回卡密；人工商品返回「待发货」，在后台交付后对方查单可取。mcy OpenApi 每个商品输出一个虚拟 SKU（`sku_id` = 商品 ID）。

#### 星屿原生 API（对接商户）

签名与上文「请求签名」完全相同（`X-Api-Key`、`X-Timestamp`、`X-Nonce`、`X-Signature`，300 秒时间窗，nonce 防重放）。对接商户的 key 调用以下接口时返回对接价：

| 方法与路径 | 说明 |
| --- | --- |
| `GET /api/v1/products` | 可见商品，含 `supply_price_cents`（对接价）、`retail_price_cents`、`stock` |
| `GET /api/v1/products/{id}` | 单品详情与实时库存 |
| `GET /api/v1/balance` | 预存款余额 |
| `POST /api/v1/balance/topup` | `{"amount_cents":10000}` 创建充值单 |
| `POST /api/v1/orders` | `{"idempotency_key":"唯一请求号","items":[{"product_id":1,"quantity":1}]}`，按对接价扣余额并立即交付；余额不足 HTTP 402 |
| `GET /api/v1/orders/{order_no}` | 查单（含交付内容） |
| `GET /api/v1/orders/{order_no}/cards` | 只取卡密，`cards` 为逐行数组 |

同一 `idempotency_key` 重复提交返回同一订单（`idempotent: true`），不会重复扣款；换了商品或数量则 409。

#### 异次元 acg-faka 签名

POST 表单，公共参数 `app_id` + `sign`，成功 `code=200`，失败 `code=0` + `msg`：

```text
sign = md5( urldecode( http_build_query( ksort( 去掉 sign 和空字符串后的全部 POST 参数 ) ) ) + "&key=" + app_key )
```

等价 Python：`hashlib.md5(("&".join(f"{k}={v}" for k, v in sorted(p.items()) if k != "sign" and v != "") + "&key=" + app_key).encode()).hexdigest()`。下单 `trade` 传 `shared_code`（= 商品 ID）、`num`、`request_no`（建议必传，作为幂等号），返回 `tradeNo`、`secret`（卡密）、`delivery_status`。

#### 萌次元 mcy-shop OpenApi 签名

POST 表单，请求头 `Api-Id: app_id`、`Api-Signature: sign`，`sign` 算法同上但**还要去掉数组参数**（与 mcy-shop `Str::generateSignature` 一致）。`trade` 传 `sku_id`、`quantity`、`trade_no`（本站以 `trade_no` 去重），返回 `contents`。

#### 独角数卡 Dujiao-Next 签名

三个请求头：`Dujiao-Next-Api-Key`、`Dujiao-Next-Timestamp`（Unix 秒，允许 ±60 秒）、`Dujiao-Next-Signature`：

```text
signature = hex( HMAC-SHA256( api_secret, METHOD + "\n" + PATH(不含 query) + "\n" + TIMESTAMP + "\n" + md5_hex(请求体字节) ) )
```

`POST /api/v1/upstream/orders` 请求体 `{"sku_id":商品ID,"quantity":1,"downstream_order_no":"下游订单号"}`，以 `downstream_order_no` 去重；余额不足 HTTP 402 `insufficient_balance`。查单返回 `fulfillment.payload` 为卡密文本。

### 上游：本站从别的站进货

1. 后台 →「上游站点」→ 新增：名称、协议（星屿 / 异次元 / 萌次元 / 独角数卡）、对方网站根地址、凭据（加密保存）、默认加价（百分比或固定金额）、同步间隔。
2. 「测试」验证凭据；「选品导入」拉取对方商品并按加价生成本地商品（以「人工交付」类型销售、库存跟随上游）；「立即同步」或后台每 N 分钟自动同步价格与库存。
3. 买家付款成功后，系统为每个上游商品建立一个采购任务并**只自动尝试一次**：成功即把上游卡密写入订单交付；超时、断连、响应异常、上游拒绝（如余额不足）都转为「待处理」，在后台概览与「上游站点」页面提示。
4. 管理员核对上游后，可「重试」（沿用同一个本地幂等号：星屿 `idempotency_key`、异次元 `request_no`、独角 `downstream_order_no`；萌次元 `trade_no` = 幂等号 md5 前 24 位）或「人工交付」。
5. 所有出站请求：仅 http/https、连接与读取超时、不跟随重定向、忽略系统代理、响应上限 8 MB，并在连接时解析 DNS，拒绝 127.0.0.0/8、10/8、172.16/12、192.168/16、169.254/16、100.64/10、::1、fc00::/7、fe80::/10 等内网与保留地址（防 SSRF / DNS 重绑定）。

### 协议核实情况

| 协议 | 依据 | 状态 |
| --- | --- | --- |
| 异次元 acg-faka | 官方文档 faka.wiki/zh-cn/dev/api.html 与 acg-faka 源码 `app/Util/Str.php`、`app/Interceptor/SharedValidation.php`、`app/Controller/Shared/Commodity.php` | 签名与字段已核实；本地双实例 mock 测试通过；未与真实站点联调 |
| 萌次元 mcy-shop | mcy-shop `kernel/Util/Str.php`（签名）与 acg-faka `app/Service/Bind/Shared.php` 的 `mcyRequest` 客户端（端点、头、字段） | OpenApi 插件服务端源码未公开；`trade_no` 是否被上游去重未核实，重试前须人工核对；未联调 |
| 独角数卡 Dujiao-Next | 官方仓库 `internal/upstream/signer.go`、`internal/app/httpserver/middleware/upstream_auth.go`、`internal/modules/upstreamapi/transport/http/*` | 签名、路由、错误码已核实；未联调 |
