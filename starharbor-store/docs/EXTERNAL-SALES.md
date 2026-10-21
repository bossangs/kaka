# 你的其他网站怎么销售同一商品

可以。主商城统一维护商品、价格、库存和订单；你自己的内网或公网 A/B 网站都通过同一套 HMAC 认证的 HTTP/JSON API 读取同一商品、创建订单、获取付款入口、查询订单和交付内容。不需要分别维护库存，也不是多商家入驻平台。库存、付款验签、自动发货和人工发货都由主商城统一处理。

按最新要求，项目不包含 PHP 客户端。示例使用通用 cURL；附带 Python 标准库小工具只负责产生签名，也可在你的任何后端语言中按相同算法重写。

## 先在商城后台建每站一把密钥

管理员登录 `/admin`，在「设置」中的 API 密钥管理创建「自有网站 A」。复制仅显示一次的 API Key/Secret，到 A 网站服务器设置环境变量：`STORE_BASE_URL=https://商城域名`、`STORE_API_KEY`、`STORE_API_SECRET`。这些只给网站服务器，不给浏览器。每把 key 只能查询自己创建的订单，主后台可以看全部订单及来源。

## cURL 怎么运行

调用方需安装 cURL 7.76+ 与 Python 3。商城 Docker 本身不需要宿主机 Python；这里只是外站对接示例的可选开发工具。签名配置保存到权限 0600 临时文件，调用后自动删除；Secret 不写到命令行、示例文件或输出。不要用 `set -x`、公共日志或公共 CI 执行凭据相关命令。

假设以上三个环境变量已在可信服务器设置，以下命令即为实际 cURL 调用：

```sh
# 商品与分类目录，商品ID、价格、库存以这里为准
sh examples/signed-request.sh GET /api/v1/products
sh examples/signed-request.sh GET /api/v1/categories

# 创建订单。先将下方请求体保存为 my-order.json
sh examples/signed-request.sh POST /api/v1/orders my-order.json

# 用返回的 SH... 订单号替换示例
sh examples/signed-request.sh GET /api/v1/orders/SH实际订单号

# 付款入口：把 payment.json 保存为 {"provider":"alipay"}
sh examples/signed-request.sh POST /api/v1/orders/SH实际订单号/checkout payment.json
```

`my-order.json` 示例：

```json
{
  "idempotency_key": "my-site-a-unique-sale-0001",
  "email": "buyer@example.com",
  "lookup_password": "BuyersOwnLookup9",
  "items": [{"product_id": 1, "quantity": 1}],
  "notes": "来自自有网站A"
}
```

每笔销售保存一个唯一幂等键，网络失败重试仍使用同一键与同一内容，新请求重新生成时间戳和 nonce。相同键但内容不同会 HTTP 409，不能当作成功；不可为了重试而创建新幂等键。

## 内网网站与公网网站

内网自有网站与公网自有网站使用完全相同的 HMAC 请求签名和 API 权限，都应由各自可信后端读取商品、创建/查询订单并获取付款入口；不要把 Secret 下发到浏览器。Docker 默认只监听 `127.0.0.1`，同机网站可用 loopback HTTP 调用；跨主机内网站应经可信反向代理或明确的局域网接口，并在防火墙中授权来源，不要默认暴露后台到互联网。

私有网络建议使用 HTTPS；如使用内网 CA，请配置系统信任或在 cURL 中使用 `--cacert /path/to/internal-ca.pem`。不要使用 `-k`，也不能用 HMAC 签名替代传输加密。当前 cURL 助手仅支持 HTTPS 及 loopback HTTP，因此内网主机之间也建议配 HTTPS。

公网真实支付回调必须仍由支付平台/网关访问一个可验证证书的公网 HTTPS 回调地址。内网站能否访问商城 API，与支付平台能否访问公网回调是两个独立问题；仅有私有地址不能声称公网支付回调能通。主商城负责付款验签、库存和自动/人工发货，外站只负责销售界面及带签名的调用。

接口本质是下面的通用 HTTP 请求，任何后端语言都能调用：

```http
POST /api/v1/orders HTTP/1.1
Content-Type: application/json
X-Api-Key: 你的APIKey
X-Timestamp: Unix秒
X-Nonce: 每次32位随机十六进制
X-Signature: HMAC-SHA256小写十六进制

实际发送的原始JSON字节
```

签名原文严格为五行：`METHOD`、`URL_PATH`、`TIMESTAMP`、`NONCE`、`SHA256(rawBody)`，用换行连接，末尾不额外换行；GET 对空字节做哈希。完整规则和错误表见 [API 说明](API.md)。小工具只生成当前这一次请求，不缓存或重复使用 nonce。

## 顾客付款和交付

从 checkout 响应读取 `checkout.url`（跳转式）或 `checkout.qr_text`（扫码式）给该订单顾客。可选 `alipay`、`wechat`、`paypal`、`bepusdt`（固定 USDT-TRC20），必须由商户先配置启用。测试时可选零元商品并用 `{"provider":"free"}` 结账；付费商品不能这样绕过收款。

买家付款后，由外站服务器查询所属订单；不要在浏览器保存商城 API Secret。`pending` 等待支付，`paid` 表示已经付款但还有手工内容，`fulfilled` 表示全部完成。零元单也是要显式结账才触发交付。`expired/cancelled` 不可付款，需要新销售流程。

自动卡密只在付款已确认后进入 `deliveries`；人工服务由管理员填写交付后也出现在这里。外站必须把订单绑定到自己的买家，只把交付内容给对应买家，不得公开整个 API 响应或把卡密写进访问日志。

浏览器回跳不能证明付款成功，主商城负责验签、金额/币种核对、USDT 网关快照核对和幂等发货。创建支付结果不确定时保留原支付单并查单/人工对账，不反复开新支付。当前没有推送给外站的订单 Webhook，采用带新签名的只读查询。
