# SEO 与海外搜索引擎推送

## 页面与 sitemap

`shop.seo.register(app, db, require_admin, product_view)` 在主应用创建完成后调用。模块创建 `seo_meta` 与 `seo_settings` 表，不修改订单、账户数据。公开页面为 `/products/<id>` 与 `/categories/<id>`；分类落地页会输出实际商品链接、售价、库存和 `/?product=ID` 首页购买 deep link。仅上架商品和含上架商品的分类进入 `/sitemap.xml`，另含首页。页面输出 escaped 的 title/description/canonical 与 Product Offer 或 ItemList JSON-LD。

canonical 必须是同源本站路径（如 `/products/1`），拒绝 `//`、`/https://`、任意 scheme、fragment、反斜线及控制字符。站点设置的 `site_canonical` 与实体 canonical 使用同一校验；`home_meta()` 返回 `title`、`description`、`canonical` 和 `robots`。

`SEO_INDEXING_ENABLED` 是全局生产安全开关；后台 `enabled` 是第二个 AND 条件，环境开关启用时后台默认启用。两者都启用才允许 index/follow，否则 `robots.txt` 和页面 meta 均禁止索引。正式环境设置 `SEO_INDEXING_ENABLED=true`，并将 `PUBLIC_BASE_URL` 填写为正式 HTTPS 站点地址。

## 管理

登录管理员后访问 `/seo-admin`，可编辑站点、商品和分类 metadata，并预览 IndexNow URL 白名单。API：

- `GET/PUT /api/admin/seo`
- `GET/PUT /api/admin/seo/<product|category>/<id>`
- `POST /api/admin/seo/indexnow`（默认 dry-run）

全局 CSRF 保护仍由主应用负责；模块额外发送 `X-CSRF-Token`。

## IndexNow

`INDEXNOW_ENABLED` 是全局开关，数据库后台 `indexnow` 是第二个 AND 条件，后台不能绕过环境开关。另设置 `INDEXNOW_KEY`（8–128 位字母数字或连字符）和可选 `INDEXNOW_ENDPOINT`。端点严格限制为官方 HTTPS 地址。真实提交请求禁止重定向；非 2xx 或网络异常返回受控错误，不泄露 traceback。显式传入的 URL 列表必须非空且全部属于白名单，空/非法列表返回 400；默认仅预览公开首页、上架商品和有效分类。实际提交必须使用 `dry_run:false`、`confirm:SUBMIT`、公网 HTTPS，测试应 mock `requests.post`，不要联网。

## 搜索引擎站点验证与提交

请在 **Google Search Console** 和 **Bing Webmaster Tools** 完成站点验证，然后手动提交 `https://站点/sitemap.xml`。IndexNow 不保证收录。
