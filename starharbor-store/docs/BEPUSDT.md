# BEpusdt USDT · TRC20 适配器

> 当前完整应用优先使用后台保存的支付配置；未保存的渠道兼容环境模板，保存后的开关与秘密以后台为准。以下环境字段用于兼容与字段参考，不会覆盖已经保存的数据库配置。详见 [后台配置](BACKEND-CONFIG.md)。

本商城新增的是**原创 HTTP 客户端适配器**，不是 BEpusdt 网关。商城不复制 GPL 网关源码、不部署网关、不连接真实主网、不发起链上交易，也不保存链上私钥；后续服务需由使用者自行部署和维护。

## 配置

见 `bepusdt.env.example`。生产默认 `BEPUSDT_ENABLED=false`。启用时必须配置 HTTPS 的 `BEPUSDT_API_URL` 和 API Token。`BEPUSDT_ALLOW_LOCAL_HTTP=true` 只允许 `localhost`、`127.0.0.1` 或 `::1` 的本地测试，不能放宽公网 HTTP。API URL 是管理员配置，绝不从请求参数读取。

商城只创建普通定额订单：`trade_type=usdt.trc20`、`fiat=CNY`、正数 `amount`，不会使用 `amount=0` 独占模式。回调和跳转 `base_url` 必须 HTTPS。网关返回的 `payment_url` 必须与配置的 API URL 同源，否则拒绝，防止反射恶意链接。

## 接口与金额

- `payment_status()` 返回 `{id,name,enabled,configured,missing}`。
- `quote(total_cents)` 原样返回 `(total_cents, "CNY")`；网关接收 CNY 法币金额，不在商城自行换算 USDT。
- `create_checkout(...)` POST `/api/v1/order/create-transaction`，校验响应的 `order_id`、`fiat`、`amount`，并返回网关确切的 `actual_amount`、`token` 地址和 `trade_id`，不自行汇率计算。
- 本地订单剩余时间不足 120 秒拒绝；有过期时间时 timeout 不超过剩余时间。
- `verify_notification` 只接受 JSON object，严格检查 CNY 金额最多两位小数、USDT `actual_amount` 为正数且最多六位小数、签名、身份字段与状态。只有 `status=2` 是 `succeeded`；`1`（等待）和 `3`（过期）为 `ignored`。返回 `address`（即 token），并保留 payload 中的 `trade_type`/`token`（若存在），供上层与创建缓存比较。

## 签名

BEpusdt 文档规定：排除空值和 `signature`，参数名按 ASCII 排序，拼接 `key=value`，末尾直接追加 API Token，再做小写 MD5。金额按 Go `fmt.Sprint` 等价规则发送，例如 `7.20` 发送为 `7.2`，避免尾零导致签名不一致。这里的 MD5 是上游协议的遗留要求，并非商城新设计；适配器不猜测或改写 canonical 规则。

## 公开参考（仅读）

- [官方 API 文档](https://github.com/v03413/BEpusdt/blob/main/docs/api/api.md)
- [官方回调文档](https://github.com/v03413/BEpusdt/blob/main/docs/notify/readme.md)
- [官方交易类型](https://github.com/v03413/BEpusdt/blob/main/docs/trade-type.md)
- [GPL-3.0 许可证](https://github.com/v03413/BEpusdt/blob/main/LICENSE)

本次只读核对上游 main commit `07164853c38ed43700d3abcaab78e832782d36fa` 的 `app/task/notify/notify.go`：Epay（旧 GET）处理器会将响应转小写并要求包含 `success` 或 `ok`；BEpusdt JSON POST 通知处理器只检查 HTTP 200，不检查响应文本。因此 API 文档与通知文档的 `success`/`ok`差异仅适用于不同通知分支，商城接收端不依赖响应文本。

## 限制与未覆盖项

适配器不含网关、链扫描器、交易广播、重试服务或地址/链上真实性验证。测试只 mock `requests.post`，不连接真实服务；商城订单层已实现幂等、缓存 `actual_amount`/`address`/`trade_id` 比较及同一交易跨订单拒绝复用；生产部署者仍需在自己的独立网关和商户网络中完成真实联调、异常对账及合规审查。上游公开文档没有定义创建响应签名，故未凭空添加响应签名校验。
