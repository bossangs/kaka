"""商品描述富文本：白名单清洗（仅标准库 html.parser）、纯文本摘要、来源信息擦除。

* products.description 存「清洗后的 HTML」或旧的纯文本（无标签时按纯文本处理，换行保留）；
* sanitize() 是唯一入口：上游导入、后台保存、前台渲染前都走它（幂等，可重复执行）；
* 图片：只保留本站 /uploads/products/<随机名> 地址；远端图片由调用方传入 image_hook 下载到本地后替换，
  下载失败或超过上限（MAX_IMAGES）直接删掉该 <img>，绝不热链远端图片；
* 链接：仅 http/https，统一加 rel="nofollow noopener noreferrer" target="_blank"；指向被擦除主机
  （上游域名）的链接只保留文字；
* 去掉 script/style/iframe 等整段内容、所有 on* 事件、style/class/id 属性、javascript:/data: 等协议。
"""
from __future__ import annotations

import hashlib
import html
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit

MAX_IMAGES = 20
MAX_LENGTH = 60000

ALLOWED = {"p", "br", "strong", "b", "em", "i", "u", "s", "ul", "ol", "li", "h2", "h3", "h4", "blockquote", "a", "img",
           "table", "thead", "tbody", "tr", "td", "th", "hr", "span", "code", "pre"}
VOID = {"br", "hr", "img"}
RENAME = {"h1": "h2", "h5": "h4", "h6": "h4", "strike": "s", "del": "s", "ins": "u", "tfoot": "tbody", "caption": "p"}
BLOCK_BREAK = {"div", "section", "article", "header", "footer", "main", "aside", "figure", "figcaption", "center", "dl", "dt", "dd", "address"}
DROP_CONTENT = {"script", "style", "iframe", "object", "embed", "noscript", "template", "svg", "math", "textarea", "select",
                "option", "head", "title", "frame", "frameset", "applet", "audio", "video", "canvas", "form", "button", "input", "link", "meta", "base"}
LOCAL_IMG = re.compile(r"^/uploads/products/[a-f0-9]{32}\.(?:jpg|png|webp|gif)$")
TAG_HINT = re.compile(r"<\s*/?\s*(?:p|br|div|span|strong|b|em|i|u|s|ul|ol|li|h[1-6]|blockquote|a|img|table|thead|tbody|tr|td|th|hr|code|pre|section|article|font|center|figure|del|strike)\b[^>]*>", re.I)
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")


def is_html(value):
    return bool(value) and bool(TAG_HINT.search(str(value)))


def pick_lang(value):
    """Multi-language JSON maps (Dujiao-Next jsonmap): zh-CN → zh → zh-Hans → zh-TW → first non-empty."""
    if isinstance(value, dict):
        for key in ("zh-CN", "zh", "zh-Hans", "zh_CN", "zh-TW"):
            if isinstance(value.get(key), str) and value[key].strip(): return value[key]
        return next((v for v in value.values() if isinstance(v, str) and v.strip()), "")
    return "" if value is None else str(value)


class Scrubber:
    """Removes identifying supplier info from text: upstream hosts (and their URLs), site names, e-mail addresses."""

    def __init__(self, hosts=(), names=(), emails=False):
        self.hosts = sorted({(h[4:] if h.startswith("www.") else h).lower() for h in hosts if h}, key=len, reverse=True)
        self.names = sorted({n.strip() for n in names if n and len(n.strip()) >= 3}, key=len, reverse=True)
        self.emails = emails

    def host_matches(self, url):
        if not self.hosts: return False
        try: host = (urlsplit(url if "//" in url else "//" + url).hostname or "").lower()
        except ValueError: return False
        return any(host == h or host.endswith("." + h) for h in self.hosts)

    def text(self, value):
        if not value: return value
        for h in self.hosts:
            e = re.escape(h)
            value = re.sub(r"(?i)(?:https?:)?//(?:[a-z0-9-]+\.)*" + e + r"(?::\d+)?[^\s\"'<>()]*", "", value)
            value = re.sub(r"(?i)[A-Za-z0-9._%+\-]+@(?:[a-z0-9-]+\.)*" + e, "", value)
            value = re.sub(r"(?i)(?<![a-z0-9.\-/])(?:[a-z0-9-]+\.)*" + e + r"(?![a-z0-9\-]|\.[a-z0-9])", "", value)
        if self.emails: value = EMAIL.sub("", value)
        for n in self.names: value = re.sub(re.escape(n), "", value, flags=re.I)
        return value


NO_SCRUB = Scrubber()


def _http_url(value):
    value = (value or "").strip()
    if not value or len(value) > 2048 or any(c in value for c in "\r\n\t\x00"): return ""
    try: parts = urlsplit(value)
    except ValueError: return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname or parts.username or parts.password: return ""
    return value


def _local_img(value):
    """Only a relative /uploads/products/<random name> is a local picture (an absolute URL may be another site's)."""
    value = (value or "").strip()
    return value if LOCAL_IMG.match(value) else ""


class _Cleaner(HTMLParser):
    def __init__(self, image_hook, scrub, max_images):
        super().__init__(convert_charrefs=True)
        self.out, self.stack, self.skip = [], [], []
        self.image_hook, self.scrub, self.max_images = image_hook, scrub, max_images
        self.images = 0
        self.unwrapped = []  # stack of booleans for <a>: True = tag dropped, text kept

    # -- helpers --
    def _open(self, tag, attrs=""):
        self.out.append(f"<{tag}{attrs}>")
        if tag not in VOID: self.stack.append(tag)

    def _close(self, tag):
        if tag not in self.stack: return
        while self.stack:
            top = self.stack.pop(); self.out.append(f"</{top}>")
            if top == tag: break

    def _last(self):
        for token in reversed(self.out):
            if token.strip(): return token
        return ""

    def _break(self):
        last = self._last()
        if last and not last.endswith(("<br>", "</p>", "</li>", "</h2>", "</h3>", "</h4>", "</blockquote>", "</table>", "</ul>", "</ol>", "</pre>", "<hr>", "<p>", "<li>", "<td>", "<th>", "<blockquote>")) and not re.search(r"<(?:td|th)[^>]*>$", last):
            self.out.append("<br>")

    # -- parser callbacks --
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self.skip:
            if tag in DROP_CONTENT and tag not in ("input", "link", "meta", "base"): self.skip.append(tag)
            return
        if tag in DROP_CONTENT:
            if tag not in ("input", "link", "meta", "base"): self.skip.append(tag)
            return
        if tag in BLOCK_BREAK: self._break(); return
        tag = RENAME.get(tag, tag)
        if tag not in ALLOWED: return
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "a":
            href = _http_url(a.get("href", ""))
            if not href or self.scrub.host_matches(href):
                self.unwrapped.append(True); return
            self.unwrapped.append(False)
            title = self.scrub.text(a.get("title", ""))[:200]
            extra = f' title="{html.escape(title)}"' if title else ""
            self._open("a", f' href="{html.escape(href)}"{extra} rel="nofollow noopener noreferrer" target="_blank"')
            return
        if tag == "img":
            self._img(a); return
        attrs_out = ""
        if tag in ("td", "th"):
            for key in ("colspan", "rowspan"):
                if a.get(key, "").isdigit() and 1 <= int(a[key]) <= 50: attrs_out += f' {key}="{int(a[key])}"'
        if tag == "ol" and a.get("start", "").isdigit(): attrs_out += f' start="{min(int(a["start"]), 100000)}"'
        if tag in ("p", "li") and tag in self.stack:
            self._close(tag)  # implicit close (<p>a<p>b, <li>a<li>b)
        self._open(tag, attrs_out)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.lower() not in VOID and not self.skip: self.handle_endtag(tag)

    def _img(self, a):
        src = (a.get("src") or a.get("data-src") or a.get("data-original") or "").strip()
        if not src or self.images >= self.max_images: return
        # with a hook (import / admin save) every source goes through it: the hook knows whose /uploads/ it is
        local = _local_img(self.image_hook(src) or "") if self.image_hook is not None else _local_img(src)
        if not local: return
        self.images += 1
        alt = self.scrub.text(a.get("alt", ""))[:200]
        size = "".join(f' {k}="{int(a[k])}"' for k in ("width", "height") if a.get(k, "").isdigit() and 0 < int(a[k]) <= 4000)
        self.out.append(f'<img src="{local}" alt="{html.escape(alt)}"{size} loading="lazy" decoding="async">')

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.skip:
            if tag == self.skip[-1]: self.skip.pop()
            return
        if tag in BLOCK_BREAK: self._break(); return
        tag = RENAME.get(tag, tag)
        if tag == "a":
            if self.unwrapped and self.unwrapped.pop(): return
            self._close("a"); return
        if tag in ALLOWED and tag not in VOID: self._close(tag)
        elif tag == "br": self.out.append("<br>")

    def handle_data(self, data):
        if self.skip or not data: return
        if "pre" not in self.stack:
            data = re.sub(r"\s+", " ", data)  # HTML whitespace semantics (source indentation is not content)
            if data == " " and (not self.out or self._last().endswith(">")) and not self._last().endswith(("</a>", "</strong>", "</b>", "</em>", "</i>", "</u>", "</s>", "</span>", "</code>")):
                return
        self.out.append(html.escape(self.scrub.text(data), quote=False))

    def handle_comment(self, data): pass
    def handle_decl(self, decl): pass
    def handle_pi(self, data): pass
    def unknown_decl(self, data): pass

    def result(self):
        while self.stack: self.out.append(f"</{self.stack.pop()}>")
        text = "".join(self.out)
        text = re.sub(r"(?:<br>\s*){3,}", "<br><br>", text)
        block = r"(?:p|h2|h3|h4|ul|ol|li|table|thead|tbody|tr|blockquote|pre)"
        text = re.sub(r"(?:\s*<br>)+\s*(<" + block + r"[\s>]|</" + block + r">|<hr>)", r"\1", text)  # no breaks hugging block tags
        text = re.sub(r"(<" + block + r">|</" + block + r">|<hr>)\s*(?:<br>\s*)+", r"\1", text)
        text = re.sub(r"^(?:\s|<br>)+|(?:\s|<br>)+$", "", text)
        text = re.sub(r"<(p|li|h2|h3|h4|blockquote|strong|b|em|i|u|s|span|code)>(?:\s|&nbsp;|\u00a0)*</\1>", "", text)
        return text.strip()


def clean_html(value, image_hook=None, scrub=NO_SCRUB, max_images=MAX_IMAGES):
    parser = _Cleaner(image_hook, scrub, max_images)
    parser.feed(str(value or "")[:MAX_LENGTH * 2]); parser.close()
    return parser.result()


def clean_plain(value, scrub=NO_SCRUB):
    value = scrub.text(html.unescape(str(value or "")).replace("\r\n", "\n").replace("\r", "\n"))
    value = re.sub(r"[ \t]+\n", "\n", value)
    return re.sub(r"\n{3,}", "\n\n", value).strip()


def sanitize(value, image_hook=None, scrub=NO_SCRUB, max_images=MAX_IMAGES):
    """Stored form of a description: cleaned HTML when the input has markup, otherwise cleaned plain text."""
    value = pick_lang(value)
    if is_html(value):
        out = clean_html(value, image_hook, scrub, max_images)
        if not to_text(out) and "<img" not in out: return ""
        return out[:MAX_LENGTH]
    return clean_plain(value, scrub)[:MAX_LENGTH]


def to_html(stored):
    """HTML for rendering. Stored HTML is re-cleaned (defence in depth, idempotent); plain text keeps its line breaks."""
    stored = str(stored or "")
    if not stored: return ""
    if is_html(stored): return clean_html(stored)
    paras = [p for p in re.split(r"\n{2,}", stored.strip()) if p.strip()]
    return "".join("<p>" + html.escape(p, quote=False).replace("\n", "<br>") + "</p>" for p in paras)


class _Text(HTMLParser):
    BREAK = {"p", "br", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "tr", "div", "pre", "hr", "table", "ul", "ol"}

    def __init__(self):
        super().__init__(convert_charrefs=True); self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in DROP_CONTENT: self.skip += 1
        elif tag in self.BREAK: self.parts.append("\n")
        elif tag in ("td", "th"): self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in DROP_CONTENT: self.skip = max(0, self.skip - 1)
        elif tag in self.BREAK: self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip: self.parts.append(data)


def to_text(stored):
    """Plain text with line breaks (for search, list cards, mail, downstream text fields)."""
    stored = str(stored or "")
    if not is_html(stored): return stored.strip()
    p = _Text(); p.feed(stored); p.close()
    text = "".join(p.parts).replace("\u00a0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def summary(stored, limit=160):
    text = re.sub(r"\s+", " ", to_text(stored)).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def absolutize(stored_html, base):
    """Cleaned HTML with local /uploads/ pictures turned into absolute URLs (for downstream resellers)."""
    base = str(base or "").rstrip("/")
    return re.sub(r'(<img src=")(/uploads/products/[a-f0-9]{32}\.(?:jpg|png|webp|gif))"', lambda m: m.group(1) + base + m.group(2) + '"', stored_html)


def digest(value):
    return hashlib.sha256(str(value or "").encode("utf-8")).hexdigest()


def local_images(stored):
    return re.findall(r'<img src="/uploads/(products/[a-f0-9]{32}\.(?:jpg|png|webp|gif))"', str(stored or ""))
