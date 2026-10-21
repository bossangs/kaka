# SEO 与海外搜索引擎推送

## 页面与 sitemap

`shop.seo.register(app, db, require_admin, product_view)` 在主应用创建完成后调用。模块创建 `seo_meta` 与 `seo_settings` 表，不修改订单、账户数据。公开页面为 `/products/<id>` 与 `/categories/<id>`；分类落地页会输出实际商品链接、售价、库存和 `/?product=ID` 首页购买 deep link。仅上架商品和含上架商品的分类进入 `/sitemap.xml`，另含首页。页面输出 escaped 的 title/description/canonical 与 Product Offer 或 ItemList JSON-LD。

canonical 必须是同源本站路径（如 `/products/1`），拒绝 `//`、`/https://`、任意 scheme、fragment、反斜线及控制字符。站点设置的 `site_canonical` 与实体 canonical 使用同一校验；`home_meta()` 返回 `title`、`description`、`canonical` 和 `robots`。

当前完整应用以数据库后台 `enabled` 设置控制是否索引，默认关闭；不要仅改 `.env` 的 `SEO_INDEXING_ENABLED` 判断实际状态。只有旧版独立模块兼容路径仍使用环境与数据库 AND 条件。将 `PUBLIC_BASE_URL` 填为正式 HTTPS 站点地址，开关以 `/seo-admin` 状态为准。

## 管理

登录管理员后访问 `/seo-admin`，可编辑站点、商品和分类 metadata，并预览 IndexNow URL 白名单。API：

- `GET/PUT /api/admin/seo`
- `GET/PUT /api/admin/seo/<product|category>/<id>`
- `POST /api/admin/seo/indexnow`（默认 dry-run）

全局 CSRF 保护仍由主应用负责；模块额外发送 `X-CSRF-Token`。

## IndexNow

当前完整应用在 `/seo-admin` 保存 `indexnow`、验证密钥（8–128 位字母数字或连字符）和官方端点，默认关闭，验证密钥加密保存；不依赖 `.env` 的 `INDEXNOW_ENABLED` 放开后台。旧版独立模块才保留环境兼容路径。端点严格限制为官方 HTTPS 地址。真实提交请求禁止重定向；非 2xx 或网络异常返回受控错误，不泄露 traceback。显式传入的 URL 列表必须非空且全部属于白名单，空/非法列表返回 400；默认仅预览公开首页、上架商品和有效分类。实际提交必须使用 `dry_run:false`、`confirm:SUBMIT`、公网 HTTPS，测试应 mock `requests.post`，不要联网。

## 搜索引擎站点验证与提交

请在 **Google Search Console** 和 **Bing Webmaster Tools** 完成站点验证，然后手动提交 `https://站点/sitemap.xml`。IndexNow 不保证收录。
