"""商品描述富文本：白名单清洗、上游四协议导入完整描述（含图片本地化与货源擦除）、同步规则（管理员改过不覆盖）、
同步描述按钮 / CLI、后台编辑清洗、前台/SEO/下游输出。网络全部 mock。"""
import json
import re

import pytest

from shop import netguard, richtext, upstream
from tests.test_product_images import GIF, PNG, FakeResponse, login_admin, make, pair, product_by_slug, upload  # noqa: F401 (pair = fixture)
from tests.test_supply_chain import create_reseller, site_creds

LOCAL = re.compile(r'<img src="(/uploads/products/[a-f0-9]{32}\.(?:png|gif|jpg|webp))"')


# ---------------- sanitizer ----------------

def test_sanitizer_whitelist_and_attributes():
    dirty = ('<div style="color:red" onclick="x()"><h1 class="t">标题</h1><p>你好<script>alert(1)</script><style>p{}</style>'
             '<iframe src="https://evil.example"></iframe><b onmouseover="y()">粗</b></p>'
             '<a href="javascript:alert(1)">坏链接</a> <a href="https://t.me/x" target="_self" style="x">TG</a>'
             '<img src="x" onerror="alert(1)"><img src="data:image/png;base64,AAAA"><svg><script>1</script></svg>'
             '<table style="w"><thead><tr><th colspan="2" onclick="z">A</th></tr></thead><tbody><tr><td rowspan="999">1</td><td>2</td></tr></tbody></table>'
             '<form><input value="x"><button>提交</button></form><!-- comment --><ul><li>一<li>二</ul></div>')
    out = richtext.sanitize(dirty)
    for bad in ("script", "style", "iframe", "onclick", "onerror", "onmouseover", "javascript:", "data:", "svg", "class=", "<form", "<input", "<button", "comment", "rowspan"):
        assert bad not in out, (bad, out)
    assert "<h2>标题</h2>" in out and "<b>粗</b>" in out and "坏链接" in out
    assert '<a href="https://t.me/x" rel="nofollow noopener noreferrer" target="_blank">TG</a>' in out
    assert '<th colspan="2">A</th>' in out and "<li>一</li><li>二</li>" in out
    assert "<img" not in out  # no local picture -> dropped, never hot-linked
    assert richtext.sanitize(out) == out  # idempotent
    # entity / tag injection in text stays escaped
    assert richtext.sanitize("<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>") == "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>"


def test_plain_text_keeps_line_breaks_and_summary():
    stored = richtext.sanitize("第一行\r\n第二行\n\n\n\n第二段")
    assert stored == "第一行\n第二行\n\n第二段"
    assert richtext.to_html(stored) == "<p>第一行<br>第二行</p><p>第二段</p>"
    assert richtext.to_text("<p>一<br>二</p><ul><li>三</li></ul>") == "一\n二\n\n三"
    assert richtext.summary("<h2>标题</h2><p>" + "很长" * 200 + "</p>", 40).endswith("…")
    assert richtext.pick_lang({"en-US": "en", "zh-TW": "繁", "zh-CN": ""}) == "繁"
    assert richtext.pick_lang({"en-US": "en"}) == "en"


def test_scrubber_removes_supplier_traces():
    scrub = upstream.scrubber_for("https://www.up.example.net", "UpShop星屿货源")
    out = richtext.sanitize('<p>官网 https://up.example.net/a?x=1 与 shop.up.example.net，客服 kf@up.example.net / boss@qq.com，'
                            'UpShop星屿货源 出品 <a href="https://up.example.net/help">帮助中心</a> <a href="https://other.example.org/">其他</a></p>', scrub=scrub)
    for word in ("up.example.net", "kf@", "boss@qq.com", "UpShop星屿货源"):
        assert word not in out, (word, out)
    assert "帮助中心" in out and "<a href" in out and "other.example.org" in out  # link to the supplier unwrapped, other kept


def test_image_hook_limit_and_failure():
    calls = []

    def hook(src):
        calls.append(src)
        return "" if "broken" in src else "/uploads/products/" + "%032x" % len(calls) + ".png"
    html = "".join(f'<img src="https://cdn.example.org/{i}.png">' for i in range(25)) + '<img src="https://cdn.example.org/broken.png">'
    out = richtext.sanitize(html, image_hook=hook)
    assert len(LOCAL.findall(out)) == richtext.MAX_IMAGES == 20 and len(calls) == 20  # stops downloading at the cap
    out = richtext.sanitize('<p>a</p><img src="https://cdn.example.org/broken.png" alt="x">', image_hook=hook)
    assert out == "<p>a</p>"


# ---------------- adapters ----------------

def respond(body):
    class R:
        status_code = 200
        def json(self): return body
    return R()


def test_adapters_pick_the_fullest_description(monkeypatch):
    dj = {"ok": True, "total": 2, "items": [
        {"id": 9, "title": {"zh-CN": "D"}, "description": {"zh-CN": ""}, "content": {"zh-CN": "<p>详情</p>", "en-US": "<p>en</p>"}, "images": [], "skus": [{"id": 5, "price_amount": "2", "stock_quantity": 1, "is_active": True}]},
        {"id": 10, "title": {"zh-CN": "E"}, "description": {"en-US": "short"}, "content": {}, "images": [], "skus": [{"id": 6, "price_amount": "2", "stock_quantity": 1, "is_active": True}]}]}
    monkeypatch.setattr(upstream, "_http", lambda m, u, **k: respond(dj))
    items = upstream.DujiaoAdapter("https://d.example.net", "k", "s").list_products()
    assert [i["description"] for i in items] == ["<p>详情</p>", "short"] and items[0]["product_id"] == "9"
    seen = []
    monkeypatch.setattr(upstream, "_http", lambda m, u, **k: seen.append(u) or respond({"ok": True, "product": {"content": {"zh-CN": "<p>单品详情</p>"}}}))
    assert upstream.DujiaoAdapter("https://d.example.net", "k", "s").describe({"product_id": "9"}) == "<p>单品详情</p>"
    assert seen[0].endswith("/api/v1/upstream/products/9")
    acg = {"code": 200, "data": [{"name": "G", "children": [{"code": "c1", "name": "A", "price": "1", "stock": 3, "description": "<p>acg 详情</p>"}]}]}
    monkeypatch.setattr(upstream, "_http", lambda m, u, **k: respond(acg))
    assert upstream.AcgFakaAdapter("https://a.example.net", "1", "k").list_products()[0]["description"] == "<p>acg 详情</p>"
    mcy = {"code": 200, "data": [{"id": 77, "name": "M", "introduce": "<p>mcy 介绍</p>", "category": {"name": "x"}, "sku": [{"id": 1, "name": "a", "stock_price": "1", "stock": 1}]}]}
    monkeypatch.setattr(upstream, "_http", lambda m, u, **k: respond(mcy))
    item = upstream.McyAdapter("https://m.example.net", "1", "k").list_products()[0]
    assert item["description"] == "<p>mcy 介绍</p>" and item["item_id"] == "77"


# ---------------- end to end through the four protocols ----------------

RICH = ('<h2>使用说明</h2><p>支持 <strong>5G</strong> 网络，<em>即买即用</em>。</p><ul><li>步骤一</li><li>步骤二</li></ul>'
        '<table><tr><th>套餐</th><th>流量</th></tr><tr><td>月卡</td><td>100GB</td></tr></table>'
        '<p>售后访问 https://supplier.example.com/help 或邮件 kf@supplier.example.com</p><script>alert(1)</script>')


def setup_supplier(sc, bh, src):
    cover = upload(sc, bh, src["id"]).json["product"]["image"]
    other = upload(sc, bh, product_by_slug(sc, "cloud-setup")["id"], data=GIF).json["product"]["image"]
    r = sc.put(f"/api/admin/products/{src['id']}", json={"description": RICH + f'<p><img src="{other}" alt="示意图"></p>'}, headers=bh)
    assert r.status_code == 200, r.json
    return cover, other


@pytest.mark.parametrize("protocol", ["starharbor", "acgfaka", "mcy", "dujiao"])
def test_import_brings_rich_description_with_local_pictures(pair, protocol):
    supplier, shop, sc, ac, state = pair
    bh = login_admin(sc)
    src = product_by_slug(sc, "creator-license")
    cover, other = setup_supplier(sc, bh, src)
    kid, creds = create_reseller(sc, bh, protocol)
    ah = login_admin(ac)
    cid, secret = site_creds(protocol, creds)
    sid = ac.post("/api/admin/upstream/sites", json={"name": "主货源站", "protocol": protocol, "base_url": "https://supplier.example.com", "cred_id": cid, "cred_secret": secret}, headers=ah).json["site"]["id"]
    rid = next(x["id"] for x in ac.get(f"/api/admin/upstream/sites/{sid}/remote-products").json["items"] if x["name"].startswith("创作工具授权"))
    r = ac.post(f"/api/admin/upstream/sites/{sid}/import", json={"remote_ids": [rid]}, headers=ah)
    assert r.status_code == 200, r.json
    pid = r.json["product_ids"][0]
    p = ac.get(f"/api/products/{pid}").json["product"]
    html = p["description_html"]
    assert "<h2>使用说明</h2>" in html and "<strong>5G</strong>" in html and "<li>步骤二</li>" in html and "<td>100GB</td>" in html
    assert "script" not in html and "supplier.example.com" not in html and "kf@" not in html
    pics = LOCAL.findall(html)
    assert len(pics) == 1 and pics[0] != other and ac.get(pics[0]).data == GIF  # downloaded, stored locally
    assert "<" not in p["description"] and "使用说明" in p["description"] and p["summary"].startswith("使用说明")
    # list card: plain summary; SEO page renders the rich text and uses plain text for meta description
    card = next(x for x in ac.get("/api/products").json["items"] if x["id"] == pid)
    assert "<" not in card["summary"]
    page = ac.get(f"/products/{p['slug']}").get_data(as_text=True)
    assert "<strong>5G</strong>" in page and pics[0] in page
    meta = re.search(r'<meta name="description" content="([^"]*)"', page).group(1)
    assert "使用说明" in meta and "&lt;" not in meta and "<" not in meta
    for body in (page, ac.get(f"/api/products/{pid}").get_data(as_text=True)):
        assert "supplier.example.com" not in body and "主货源站" not in body


def test_sync_updates_unedited_descriptions_only(pair):
    supplier, shop, sc, ac, state = pair
    bh = login_admin(sc)
    src = product_by_slug(sc, "creator-license"); upload(sc, bh, src["id"])
    sc.put(f"/api/admin/products/{src['id']}", json={"description": "<p>旧描述</p>"}, headers=bh)
    kid, creds = create_reseller(sc, bh, "dujiao")
    ah = login_admin(ac)
    sid = ac.post("/api/admin/upstream/sites", json={"name": "D", "protocol": "dujiao", "base_url": "https://supplier.example.com", "cred_id": creds["api_key"], "cred_secret": creds["api_secret"]}, headers=ah).json["site"]["id"]
    rids = [x["id"] for x in ac.get(f"/api/admin/upstream/sites/{sid}/remote-products").json["items"] if x["name"].startswith(("创作工具授权", "云端配置"))]
    r = ac.post(f"/api/admin/upstream/sites/{sid}/import", json={"remote_ids": rids}, headers=ah)
    a, b = r.json["product_ids"]
    first = lambda pid: ac.get(f"/api/products/{pid}").json["product"]["description_html"]
    pa, pb = (a, b) if "旧描述" in first(a) else (b, a)
    # admin edits product pb by hand
    ac.put(f"/api/admin/products/{pb}", json={"description": "我自己写的\n第二行"}, headers=ah)
    # upstream changes both descriptions
    sc.put(f"/api/admin/products/{src['id']}", json={"description": "<p>新描述 <b>v2</b></p>"}, headers=bh)
    notes = product_by_slug(sc, "cloud-setup")
    sc.put(f"/api/admin/products/{notes['id']}", json={"description": "<p>上游也改了这个</p>"}, headers=bh)
    assert ac.post(f"/api/admin/upstream/sites/{sid}/sync", json={}, headers=ah).status_code == 200
    assert "新描述 <b>v2</b>" in first(pa)
    assert first(pb) == "<p>我自己写的<br>第二行</p>"  # manual edit never overwritten
    # 「同步描述」 button reports the skipped one; nothing changes when upstream is unchanged
    r = ac.post("/api/admin/upstream/fill-descriptions", json={"site_id": sid}, headers=ah)
    assert r.status_code == 200 and r.json["skipped_edited"] == 1 and r.json["updated"] == 0, r.json
    # admin clears the description -> next sync fills it again
    ac.put(f"/api/admin/products/{pb}", json={"description": ""}, headers=ah)
    with shop.app_context():
        shop.db().execute("UPDATE upstream_products SET desc_hash=? WHERE product_id=?", (richtext.digest(""), pb))
    r = ac.post("/api/admin/upstream/fill-descriptions", json={}, headers=ah)
    assert r.json["updated"] == 1 and "上游也改了这个" in first(pb)


def test_cli_fills_legacy_empty_descriptions_and_reports_missing(pair):
    supplier, shop, sc, ac, state = pair
    bh = login_admin(sc)
    src = product_by_slug(sc, "creator-license"); upload(sc, bh, src["id"])
    sc.put(f"/api/admin/products/{src['id']}", json={"description": "<p>完整详情</p>"}, headers=bh)
    kid, creds = create_reseller(sc, bh, "dujiao")
    ah = login_admin(ac)
    sid = ac.post("/api/admin/upstream/sites", json={"name": "D", "protocol": "dujiao", "base_url": "https://supplier.example.com", "cred_id": creds["api_key"], "cred_secret": creds["api_secret"]}, headers=ah).json["site"]["id"]
    rid = next(x["id"] for x in ac.get(f"/api/admin/upstream/sites/{sid}/remote-products").json["items"] if x["name"].startswith("创作工具授权"))
    pid = ac.post(f"/api/admin/upstream/sites/{sid}/import", json={"remote_ids": [rid]}, headers=ah).json["product_ids"][0]
    with shop.app_context():  # simulate a product imported by the old version: empty description, no hashes
        shop.db().execute("UPDATE products SET description='' WHERE id=?", (pid,))
        shop.db().execute("UPDATE upstream_products SET desc_hash='',remote_desc_hash=''")
    out = shop.test_cli_runner().invoke(args=["fill-upstream-descriptions"])
    assert out.exit_code == 0, out.output
    assert json.loads(out.output)["updated"] == 1
    assert ac.get(f"/api/products/{pid}").json["product"]["description_html"] == "<p>完整详情</p>"
    # legacy import that is still the old plain-text copy counts as unedited and gets upgraded too
    with shop.app_context():
        shop.db().execute("UPDATE products SET description='完整详情' WHERE id=?", (pid,))
        shop.db().execute("UPDATE upstream_products SET desc_hash='',remote_desc_hash=''")
    out = shop.test_cli_runner().invoke(args=["fill-upstream-descriptions"])
    assert json.loads(out.output)["updated"] == 1


def test_failed_description_picture_is_dropped(pair):
    supplier, shop, sc, ac, state = pair
    bh = login_admin(sc)
    src = product_by_slug(sc, "creator-license")
    setup_supplier(sc, bh, src)
    kid, creds = create_reseller(sc, bh, "mcy")
    ah = login_admin(ac)
    sid = ac.post("/api/admin/upstream/sites", json={"name": "M", "protocol": "mcy", "base_url": "https://supplier.example.com", "cred_id": creds["app_id"], "cred_secret": creds["app_key"]}, headers=ah).json["site"]["id"]
    rid = next(x["id"] for x in ac.get(f"/api/admin/upstream/sites/{sid}/remote-products").json["items"] if x["name"].startswith("创作工具授权"))
    state["broken_images"] = True
    pid = ac.post(f"/api/admin/upstream/sites/{sid}/import", json={"remote_ids": [rid]}, headers=ah).json["product_ids"][0]
    html = ac.get(f"/api/products/{pid}").json["product"]["description_html"]
    assert "<img" not in html and "使用说明" in html


def test_admin_edit_sanitizes_and_downloads_remote_pictures(tmp_path, monkeypatch):
    app = make(tmp_path, "solo", "S" * 48); c = app.test_client(); h = login_admin(c)
    pid = product_by_slug(c, "creator-license")["id"]
    seen = []

    class R:
        status_code, headers, content = 200, {"Content-Type": "image/png"}, PNG

    def fake(method, url, **kw):
        seen.append(url)
        if "missing" in url: raise ConnectionError("x")
        return R()
    monkeypatch.setattr(netguard, "request", fake)
    r = c.put(f"/api/admin/products/{pid}", json={"description": '<p onclick="x">介绍<img src="https://cdn.example.org/a.png"><img src="https://cdn.example.org/missing.png"><img src="http://127.0.0.1/x.png"><img src="/relative.png"></p><script>1</script>'}, headers=h)
    assert r.status_code == 200, r.json
    item = next(p for p in c.get("/api/admin/products").json["items"] if p["id"] == pid)
    src = item["description_source"]
    pics = LOCAL.findall(src)
    assert len(pics) == 1 and c.get(pics[0]).data == PNG and "onclick" not in src and "script" not in src
    assert seen == ["https://cdn.example.org/a.png", "https://cdn.example.org/missing.png"]  # private address blocked by the guard, relative path not fetched
    # replacing the description deletes the picture that is no longer used
    c.put(f"/api/admin/products/{pid}", json={"description": "纯文本"}, headers=h)
    assert c.get(pics[0]).status_code == 404


def test_downstream_outputs_cleaned_html_with_absolute_pictures(pair):
    supplier, shop, sc, ac, state = pair
    bh = login_admin(sc)
    src = product_by_slug(sc, "creator-license")
    cover, other = setup_supplier(sc, bh, src)
    absolute = "https://supplier.example.com" + other
    from shop.supply import php_sign
    kid, creds = create_reseller(sc, bh, "acgfaka")
    form = {"app_id": creds["app_id"], "code": str(src["id"])}; form["sign"] = php_sign(form, creds["app_key"])
    desc = sc.post("/shared/commodity/item", data=form).json["data"]["description"]
    assert absolute in desc and "<h2>使用说明</h2>" in desc and "script" not in desc
    kid, creds = create_reseller(sc, bh, "mcy")
    data = {"id": str(src["id"])}
    item = sc.post("/plugin/open-api/item", data=data, headers={"Api-Id": creds["app_id"], "Api-Signature": php_sign(data, creds["app_key"], drop_arrays=True)}).json["data"]
    assert absolute in item["introduce"]
    kid, creds = create_reseller(sc, bh, "dujiao")
    listed = upstream.DujiaoAdapter("https://supplier.example.com", creds["api_key"], creds["api_secret"])
    raw = {}
    orig = upstream._http
    def capture(m, u, **k):
        r = orig(m, u, **k); raw.setdefault("body", r.json()); return r
    upstream._http = capture
    try: listed.list_products()
    finally: upstream._http = orig
    p = next(x for x in raw["body"]["items"] if x["id"] == src["id"])
    assert isinstance(p["title"], dict) and isinstance(p["content"], dict) and absolute in p["content"]["zh-CN"]
    assert "<" not in p["description"]["zh-CN"] and p["description"]["zh-CN"].startswith("使用说明")


def test_div_layouts_collapse_to_single_breaks():
    src = ('<div class="g">\n  <div class="c">\n    <span>归属地</span>\n    <div class="v">香港</div>\n  </div>\n'
           '  <div class="c">\n    <span>卡类型</span>\n    <div class="v">实体 SIM 卡</div>\n  </div>\n</div>\n<h2>标题</h2>\n<div><p>段落 <b>粗</b> 文字</p></div>')
    out = richtext.sanitize(src)
    assert out == "<span>归属地</span> <br>香港<br><span>卡类型</span> <br>实体 SIM 卡<h2>标题</h2><p>段落 <b>粗</b> 文字</p>"
    assert richtext.sanitize("<pre>a\n   b</pre>") == "<pre>a\n   b</pre>"  # whitespace kept inside <pre>
