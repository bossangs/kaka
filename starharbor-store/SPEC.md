# 原创商城协作接口契约

项目名：星屿 STARHARBOR。原创深海蓝+冰川薄荷+暖白视觉，绝不复制Dujiao前后台源码/品牌。Python Flask + SQLite + 原创HTML/CSS/JS；同源前台/后台。响应JSON统一 {ok:true,...字段}；错误 {ok:false,error:"中文/机器说明"}。所有货币整数分CNY，禁止客户端定价。后端负责校验和事务。

## 前端使用的接口
所有写API（含登录注册）都需 header X-CSRF-Token，从 GET /api/bootstrap 取得；会话cookie同源发送。
- GET /api/bootstrap -> {ok,shop:{name,tagline,currency},csrf_token,user:null|{id,email,role},payments:[{id,name,enabled}]}
- GET /api/categories -> {ok,items:[{id,name,slug}]}
- GET /api/products?category=ID&q=文字 -> {ok,items:[{id,name,description,price_cents,delivery_type:'auto'|'manual',stock,category_id,accent,badge,active}],...}
- GET /api/products/<int:id> -> {ok,product:{...}}
- POST /api/auth/register {email,password} -> {ok,user}; POST /api/auth/login {email,password} -> {ok,user}; POST /api/auth/logout
- POST /api/orders {items:[{product_id,quantity}],email,lookup_password,notes} -> {ok,order:{order_no,status,total_cents,currency,email,notes,created_at,items:[{name,quantity,unit_cents}],deliveries:[]},order_token:随机字符串}；游客需邮箱+至少8位查询密码。order_token仅生成一次，后续GET/checkout可携带X-Order-Token。
- POST /api/orders/lookup {order_no,email,lookup_password} -> {ok,order,order_token}（只返回授权订单）
- GET /api/orders/<order_no> -> {ok,order}；登录所属用户或X-Order-Token
- GET /api/orders -> {ok,items:[order]} 登录用户自己的订单
- POST /api/orders/<order_no>/checkout {provider:'alipay'|'wechat'|'paypal'|'free'} -> {ok,order?,checkout:{kind:'redirect'|'qr'|'free',url?,qr_text?}}，需同样授权。free仅总额0合法。
- POST /api/payments/paypal/return {payment_no,token} -> capture + verify，需订单归属授权和csrf
- GET /api/admin/dashboard -> {ok,stats:{revenue_cents,paid_orders,pending_orders,products,available_cards},recent_orders:[order],low_stock:[product]}
- GET/POST /api/admin/categories {name,slug}; PUT/DELETE /api/admin/categories/<id>
- GET/POST /api/admin/products；POST/PUT payload {name,description,price_cents,delivery_type,category_id,stock,accent,badge,active}; PUT/DELETE /api/admin/products/<id>，删为下架
- POST /api/admin/products/<id>/cards {codes:["卡密1","卡密2"]}；GET同路径 -> 仅数量/状态，不默认暴露卡密
- GET /api/admin/orders?status= -> {ok,items:[order]}
- POST /api/admin/orders/<order_no>/fulfill {content:'手工发货内容'} -> {ok,order}；只对已支付的manual订单发货
- GET /api/admin/settings -> {ok,shop:{...},payments:[{id,name,enabled,configured,missing:[]}]}
- PUT /api/admin/settings {name,tagline} -> {ok,shop}
- GET /api/admin/api-keys -> {ok,items:[{id,name,prefix,active,created_at}]}；POST {name} -> {ok,key_id,api_key,api_secret} secret只显示一次；DELETE /api/admin/api-keys/<id> 撤销

订单状态：pending(未付),paid(待手工),fulfilled(全部发货),expired(过期),cancelled。auto会在payment success事务分配卡密；订单可混合auto/manual，手工fulfill填剩余手工商品；订单deliveries [{product_name,content,delivery_type}] 仅支付后可见。

## 后端与支付模块约定
shop/payments.py 由支付代理实现，后端调用：
- payment_status() -> [{id,name,enabled,configured,missing:[]}]
- create_checkout(provider,payment:dict,order:dict,base_url:str) -> {kind,url?,qr_text?,provider_order_id?}
payment字段 payment_no,amount_cents,currency；order字段order_no,email。base_url来自PUBLIC_BASE_URL配置不是用户Host。
- verify_notification(provider,raw_body:bytes,headers:dict,form:dict) -> {event_id,payment_no,provider_transaction_id,amount_cents:int,currency,status:'succeeded'|'ignored'}；失败抛ValueError。
- capture_paypal(payment:dict,provider_order_id:str) -> 同样标准事件，返回金额/币种由后端严格匹配。
create_checkout/capture可网络请求；notify验签支付宝本地RSA2，微信本地RSA+AESGCM，PayPal官方verify-webhook-signature。未配置/未启用抛ValueError并绝不能fallback模拟支付。
回调 POST /api/payments/notify/alipay|wechat|paypal，免csrf但必须验签。同步return不能作为付款依据。支付宝回应纯success，微信JSON SUCCESS，PayPal200。

## 签名 API
前缀 /api/v1；headers X-Api-Key, X-Timestamp(Unix秒), X-Nonce(随机16+), X-Signature；HMAC_SHA256(secret, METHOD+'\n'+PATH+'\n'+TIMESTAMP+'\n'+NONCE+'\n'+SHA256(rawbody))。PATH不含query。时间窗300秒；nonce持久化唯一防重放。server用constant-time比较。
GET /api/v1/products, GET /api/v1/categories；POST /api/v1/orders (同订单payload，另idempotency_key必填，普通商户API创建订单非自动余额扣款)；GET /api/v1/orders/<no>仅所属api_key；POST /api/v1/orders/<no>/checkout同provider。API创建订单仍需真实支付，没余额功能。卡密只在付款后订单payload可见。

安全：APP_SECRET_KEY+ADMIN_EMAIL+ADMIN_PASSWORD必填强校验；DEMO_SEED=false默认；生产不含标记支付成功接口。SQLite BEGIN IMMEDIATE原子库存预留，过期释放；唯一卡密，防重复发货；订单token只存hash。SQL参数化；HTML escape；XSS不使用innerHTML插入用户文本；密钥仅环境变量，支付缺凭证禁用；基础登录/查单限流。代码只写各自约定的文件。
