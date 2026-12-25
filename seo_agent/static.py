"""Plain HTML sites over FTP / FTPS / SFTP. Same methods as the WordPress client, so every agent feature works the same way.
Secrets (GitHub): <PREFIX>_FTP_HOST, <PREFIX>_FTP_USER, <PREFIX>_FTP_PASSWORD.  Site columns: ftp_protocol, ftp_port, ftp_root, blog_path, template_url, and for PHP / other blog layouts post_layout ('dir' = blog/<slug>/index.<ext>, 'file' = blog/<slug>.<ext>), post_ext ('html' or 'php'), blog_index (file name of the blog list page; start it with / when it is outside the blog folder, e.g. /blog.html), host_aliases (comma list of other domain names the sitemap may use, e.g. an old domain), card_html (the blog-list card in the site's own design), default_image, default_category, template_mode ('source' = copy the template file as it is, 'rendered' = copy what the browser gets, use it when the template is a PHP page built from include files).
Every change keeps a backup under <root>/.sab/ and marks its edit with <!--sab:ID--> comments, so rollback removes exactly that edit."""
import os, re, io, json, time, html, zlib, posixpath, datetime as dt
from urllib.parse import urlparse, urljoin
import requests
from .wp import WP, secret
from . import placement
from .humanize import plain, count_words

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"}
FTP_TIMEOUT = int(os.environ.get("FTP_TIMEOUT", "180"))   # seconds without an answer; shared hosts can be slow with pictures
RISKY = re.compile(r"(?i)\b(guarantee[ds]?|100\s?%|no risk|risk[- ]free|cure[ds]?|miracle|best (?:doctor|surgeon|clinic)|number one|#1)\b")


_last_id = 0
def new_id():
    """Number of a change and its backup: the time in milliseconds, never the same twice in one run."""
    global _last_id; _last_id = max(_last_id + 1, int(time.time() * 1000)); return _last_id

# ---------- transport ----------
class Remote:
    def __init__(self, proto, host, user, pw, port=None):
        self.proto = (proto or "ftp").lower(); self.host, self.user, self.pw, self.port = host, user, pw, port; self.c = None; self._sftp = None
    def connect(self):
        if self.proto == "sftp":
            import paramiko
            t = paramiko.Transport((self.host, int(self.port or 22))); t.connect(username=self.user, password=self.pw); self._sftp = paramiko.SFTPClient.from_transport(t); return self
        import ftplib
        c = (ftplib.FTP_TLS if self.proto == "ftps" else ftplib.FTP)(); c.connect(self.host, int(self.port or 21), timeout=FTP_TIMEOUT); c.login(self.user, self.pw)
        if self.proto == "ftps": c.prot_p()
        c.set_pasv(True); self.c = c; return self
    def read(self, path):
        try:
            if self._sftp:
                with self._sftp.open(path, "rb") as f: return f.read()
            b = io.BytesIO(); self.c.retrbinary("RETR " + path, b.write); return b.getvalue()
        except Exception as e:
            if "550" in str(e) or "No such file" in str(e) or isinstance(e, FileNotFoundError) or "not found" in str(e).lower(): return None
            raise
    def delete(self, path):
        if self._sftp: self._sftp.remove(path)
        else: self.c.delete(path)
    def mkdirs(self, d):
        parts = [p for p in d.split("/") if p]; cur = "/" if d.startswith("/") else ""
        for p in parts:
            cur = posixpath.join(cur, p)
            try:
                if self._sftp: self._sftp.stat(cur)
                else: self.c.cwd(cur); self.c.cwd("/")
            except Exception:
                (self._sftp.mkdir if self._sftp else self.c.mkd)(cur)
    def write(self, path, data):
        self.mkdirs(posixpath.dirname(path))
        if self._sftp:
            with self._sftp.open(path, "wb") as f: f.write(data)
        else: self.c.storbinary("STOR " + path, io.BytesIO(data))
    def listdir(self, d):
        """[(name, is_dir)]. Tries MLSD, then plain LIST (many shared hosts do not support MLSD). On failure returns [] and keeps the reason in self.last_error."""
        self.last_error = None
        try:
            if self._sftp:
                import stat
                return [(a.filename, stat.S_ISDIR(a.st_mode)) for a in self._sftp.listdir_attr(d)]
            out = []
            try:
                for n, f in self.c.mlsd(d, facts=["type"]):
                    if f.get("type") in ("file", "dir"): out.append((n, f["type"] == "dir"))
                return out
            except Exception as e1:
                self.last_error = f"MLSD failed: {str(e1)[:80]}"
                lines = []; self.c.retrlines("LIST " + d, lines.append)
                for ln in lines:
                    parts = ln.split(None, 8)
                    if len(parts) >= 9 and parts[8] not in (".", ".."): out.append((parts[8], ln.startswith("d")))
                self.last_error = None; return out
        except Exception as e:
            self.last_error = (self.last_error + "; " if self.last_error else "") + f"LIST failed: {str(e)[:80]}"; return []
    def drop(self):
        """Forget a broken connection without talking to the server (a polite QUIT on a dead line would wait for the whole timeout)."""
        c, self.c, self._sftp = (self._sftp or self.c), None, None
        try: c.close()
        except Exception: pass
    def close(self):
        try: (self._sftp.close() if self._sftp else self.c.quit())
        except Exception: pass


# ---------- pure HTML edits (tested without a server) ----------
def _esc(s): return html.escape(s, quote=True)
TITLE = re.compile(r"<title[^>]*>.*?</title>", re.S | re.I)
def _meta_rx(attr, name): return re.compile(r'<meta\b(?=[^>]*\b%s=["\']%s["\'])[^>]*>' % (attr, re.escape(name)), re.I)
TAGS = {"title": TITLE, "meta": _meta_rx("name", "description"), "og_title": _meta_rx("property", "og:title"), "og_desc": _meta_rx("property", "og:description"),
        "tw_title": _meta_rx("name", "twitter:title"), "tw_desc": _meta_rx("name", "twitter:description")}
def get_tags(h): return {k: (m.group(0) if (m := rx.search(h)) else None) for k, rx in TAGS.items()}
def _set_content(tag, val):
    if re.search(r'\bcontent=["\']', tag, re.I): return re.sub(r'(\bcontent=)(["\']).*?\2', lambda m: f'{m.group(1)}"{_esc(val)}"', tag, count=1, flags=re.S | re.I)
    return tag.replace("<meta", f'<meta content="{_esc(val)}"', 1)
def put_tags(h, tags):
    for k, raw in tags.items():
        rx = TAGS[k]
        if raw is None: h = rx.sub("", h, count=1)
        elif rx.search(h): h = rx.sub(lambda m: raw, h, count=1)
        elif k == "meta": h = TITLE.sub(lambda m: m.group(0) + f"\n{raw}", h, count=1) if TITLE.search(h) else h.replace("</head>", raw + "\n</head>", 1)
    return h
def new_seo(h, title, meta):
    old = get_tags(h); new = {}
    new["title"] = TITLE.sub(lambda m: f"<title>{_esc(title)}</title>", old["title"] or "<title></title>", count=1)
    new["meta"] = _set_content(old["meta"], meta) if old["meta"] else f'<meta name="description" content="{_esc(meta)}">'
    for k, v in (("og_title", title), ("tw_title", title), ("og_desc", meta), ("tw_desc", meta)):
        if old[k]: new[k] = _set_content(old[k], v)
    return old, put_tags(h, new)

def _mark(mid, inner): return f"<!--sab:{mid}-->{inner}<!--/sab:{mid}-->"
def _bad_schema(o):
    if isinstance(o, dict):
        t = o.get("@type"); ts = t if isinstance(t, list) else [t]
        if any(isinstance(x, str) and re.search(r"(?i)rating|review", x) for x in ts) or any(re.search(r"(?i)rating|review", k) for k in o if k != "@type" and k.lower().startswith(("aggregate", "review", "rating"))): return True
        return any(_bad_schema(v) for v in o.values())
    if isinstance(o, list): return any(_bad_schema(v) for v in o)
    return False
def add_schema(h, mid, json_ld):
    data = json_ld if not isinstance(json_ld, str) else json.loads(json_ld)
    if _bad_schema(data): raise RuntimeError("Rating or Review schema is not allowed")
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    tag = _mark(mid, f'<script type="application/ld+json" data-sab="{mid}">{blob}</script>')
    if "</head>" not in h.lower(): raise RuntimeError("no </head> in this file")
    i = h.lower().rindex("</head>"); return h[:i] + tag + "\n" + h[i:]

SKIP = {"a", "script", "style", "title", "button", "textarea", "select", "option", "head", "h1", "h2", "h3", "h4", "h5", "h6", "svg", "noscript", "label"}
def add_link(h, mid, anchor, url, own_host):
    u = urlparse(url)
    if u.netloc and u.netloc.lower().replace("www.", "") != own_host.replace("www.", ""): raise RuntimeError("links to other sites are not allowed")
    body0 = re.search(r"<body\b[^>]*>", h, re.I); start = body0.end() if body0 else 0
    toks = re.split(r"(<!--.*?-->|<[^>]+>)", h[start:], flags=re.S); stack = []; rx = re.compile(re.escape(anchor.strip()), re.I)
    for n, t in enumerate(toks):
        if t.startswith("<!--"): continue
        if t.startswith("<"):
            m = re.match(r"<(/?)([a-zA-Z0-9]+)", t)
            if m and not t.endswith("/>") and m.group(2).lower() not in ("br", "img", "hr", "input", "meta", "link"):
                nm = m.group(2).lower()
                if m.group(1):
                    if nm in stack: del stack[len(stack) - 1 - stack[::-1].index(nm):]
                else: stack.append(nm)
            continue
        if SKIP & set(stack) or not t.strip(): continue
        m = rx.search(t)
        if m:
            toks[n] = t[:m.start()] + _mark(mid, f'<a href="{_esc(url)}" data-sab="{mid}">{m.group(0)}</a>') + t[m.end():]
            return h[:start] + "".join(toks)
    raise RuntimeError(f"'{anchor}' is not in normal body text (it may sit in a heading or an existing link)")

HEAD = re.compile(r"<h([1-6])\b[^>]*>(.*?)</h\1>", re.S | re.I)
def _insert_at(h, pos, block): return h[:pos] + block + h[pos:]
def _wrapper_start(h, pos, levels=1):
    """Step out of up to `levels` wrapper tags (div or section) that open right before a heading, so the new block sits beside the old one, not inside it."""
    for _ in range(levels):
        m = re.search(r"<(section|div)\b[^>]*>\s*$", h[:pos], re.I)
        if not m: break
        pos = m.start()
    return pos
def _end_pos(h):
    for pat in (r"</main>", r"</article>", r"<footer\b", r"</body>"):
        ms = list(re.finditer(pat, h, re.I))
        if ms: return ms[-1].start()
    return len(h)
def add_section(h, mid, section_html, position="before_faq"):
    """position: 'before_faq' | 'after_faq' | 'end' | {"after_heading": "<heading text>", "occurrence": 1}"""
    position = placement.normalize(position)
    block = _mark(mid, f'<div data-sab="{mid}">{section_html}</div>'); heads = [(m.start(), m.end(), int(m.group(1)), re.sub(r"<[^>]+>", "", m.group(2))) for m in HEAD.finditer(h)]
    if isinstance(position, dict):
        tgt = placement.pick_heading(heads, position["after_heading"], position.get("occurrence", 1))
        if not tgt: raise RuntimeError(f"The heading '{position['after_heading']}' was not found on this page (or more than one heading matches). Nothing was changed. Pick the heading again.")
        nxt = next((x for x in heads if x[0] >= tgt[1] and x[2] <= tgt[2]), None)
        pos = min(_wrapper_start(h, nxt[0], 3), _end_pos(h)) if nxt else _end_pos(h)
        return _insert_at(h, pos, "\n" + block + "\n")
    faq = next((x for x in heads if re.search(r"(?i)\bfaq|frequently asked", x[3])), None)
    if position != "end" and faq:
        if position == "after_faq":
            nxt = next((x for x in heads if x[0] > faq[0] and x[2] <= faq[2]), None)
            pos = _wrapper_start(h, nxt[0]) if nxt else _end_pos(h)
        else: pos = _wrapper_start(h, faq[0])
    else: pos = _end_pos(h)
    return _insert_at(h, pos, "\n" + block + "\n")
def remove_mod(h, mid):
    rx = re.compile(r"<!--sab:%s-->(.*?)<!--/sab:%s-->" % (mid, mid), re.S)
    def f(m):
        inner = m.group(1); a = re.fullmatch(r'<a [^>]*data-sab="%s"[^>]*>(.*?)</a>' % mid, inner, re.S)
        return a.group(1) if a else ""
    new, n = rx.subn(f, h); return new, n > 0

# ---------- image alt text (kind 'alt'): fill EMPTY alt attributes only, never overwrite an alt that is already written ----------
IMG = re.compile(r"<img\b[^>]*>", re.I)
SRC_ATTRS = ("src", "data-src", "data-lazy-src", "data-original")
def _attr(tag, name):
    m = re.search(r'\s%s\s*=\s*(?:"([^"]*)"|\'([^\']*)\')' % re.escape(name), tag, re.I)
    return None if not m else (m.group(1) if m.group(1) is not None else m.group(2))
def img_key(src):
    """Stable key for an image file: file name without folders, query, size suffix (-300x200) and extension. 'a/b/Hero-Img-300x200.jpg?x=1' -> 'hero-img'."""
    f = posixpath.basename(urlparse(html.unescape(src or "")).path).lower()
    f = re.sub(r"\.[a-z0-9]{2,5}$", "", f)
    return re.sub(r"-\d{2,4}x\d{2,4}$", "", f)
def img_keys(tag):
    ks = {img_key(_attr(tag, a)) for a in SRC_ATTRS if _attr(tag, a)}
    ss = _attr(tag, "srcset") or _attr(tag, "data-srcset") or ""
    ks |= {img_key(x.split()[0]) for x in ss.split(",") if x.strip()}
    return {k for k in ks if k}
def add_alt(h, mid, items):
    """items: [{"src": "...", "alt": "..."}]. Returns (new_html, pairs). Only <img> tags whose alt is missing or empty are changed.
    Each changed tag is wrapped in <!--sab:ID-->..<!--/sab:ID--> and gets data-sab="ID". pairs lets rollback put the old tag back."""
    want = {}
    for it in items:
        a = re.sub(r"\s+", " ", str(it.get("alt") or "")).strip()
        k = img_key(it.get("src"))
        if k and a: want.setdefault(k, a)
    if not want: raise RuntimeError("no usable image and alt text in this change")
    pairs = []
    # never touch images that sit inside <script>, <style> or comments
    parts = re.split(r"(<script\b.*?</script>|<style\b.*?</style>|<!--.*?-->)", h, flags=re.S | re.I)
    for i in range(0, len(parts), 2):
        def fix(m):
            tag = m.group(0); cur = _attr(tag, "alt")
            if cur is not None and cur.strip(): return tag
            hit = [k for k in img_keys(tag) if k in want]
            if not hit: return tag
            alt = _esc(want[hit[0]])
            base = re.sub(r'\s+alt\s*=\s*(?:"[^"]*"|\'[^\']*\')', "", tag, count=1, flags=re.I)
            base = re.sub(r'\s+alt(?=[\s/>])(?!\s*=)', "", base, count=1, flags=re.I)
            end = "/>" if base.rstrip().endswith("/>") else ">"
            base = base.rstrip()[: -len(end)].rstrip()
            new = f'{base} alt="{alt}" data-sab="{mid}"{" /" if end == "/>" else ""}>'
            wrapped = _mark(mid, new); pairs.append({"old": tag, "new": wrapped}); return wrapped
        parts[i] = IMG.sub(fix, parts[i])
    if not pairs: raise RuntimeError("none of the images was found without alt text on this page (already fixed, or the file name does not match)")
    return "".join(parts), pairs
def revert_alt(h, pairs):
    n = 0
    for p in pairs:
        if p["new"] in h: h = h.replace(p["new"], p["old"]); n += 1
    return h, n > 0


# ---------- own-address helpers for new posts (pure, tested without a server) ----------
def bare_host(h): return re.sub(r"^www\.", "", (h or "").strip().lower())
def host_of(u): return bare_host(urlparse(u if "//" in (u or "") else "//" + (u or "")).netloc.split("@")[-1].split(":")[0])
RATING_ATTR = re.compile(r'\s(?:itemtype\s*=\s*(["\'])[^"\']*(?:Rating|Review)[^"\']*\1|itemprop\s*=\s*(["\'])(?:aggregateRating|review|reviewRating|ratingValue|reviewCount|ratingCount|bestRating|worstRating)\2)', re.I)
CANON_TAG = re.compile(r'<link\b(?=[^>]*\brel=["\']canonical["\'])[^>]*>\s*', re.I)
HREFLANG_TAG = re.compile(r'<link\b(?=[^>]*\brel=["\']alternate["\'])(?=[^>]*\bhreflang=)[^>]*>\s*', re.I)
LDJSON_TAG = re.compile(r'<script\b[^>]*application/ld\+json[^>]*>.*?</script>\s*', re.S | re.I)
def _into_head(h, tag):
    """Insert a tag just before </head> (any letter case); appended at the end when the file has no </head>."""
    m = list(re.finditer(r"</head\s*>", h, re.I))
    return h[:m[-1].start()] + tag + "\n" + h[m[-1].start():] if m else h + tag
def _put_meta(h, attr, name, value, add=True):
    """Set one <meta {attr}="{name}" content=...>: the first tag gets the value, extra copies are removed, and a missing tag is added when add=True."""
    rx = _meta_rx(attr, name); tags = rx.findall(h)
    if tags:
        h = rx.sub("", h, count=len(tags) - 1) if len(tags) > 1 else h   # drop duplicates, keep the last
        return rx.sub(lambda m: _set_content(m.group(0), value), h, count=1)
    return _into_head(h, f'<meta {attr}="{name}" content="{_esc(value)}">') if add else h
def foreign_hosts(h, own_host, aliases=()):
    """Hosts the template page declares as its own address (canonical, og:url, twitter:url, hreflang) that are not this site's domain, plus the site's host_aliases."""
    own = bare_host(own_host); out = {bare_host(a) for a in aliases if a}
    for m in list(CANON_TAG.finditer(h)) + list(HREFLANG_TAG.finditer(h)) + [x for n in ("og:url",) for x in _meta_rx("property", n).finditer(h)] + list(_meta_rx("name", "twitter:url").finditer(h)):
        v = _attr(m.group(0), "href") or _attr(m.group(0), "content")
        if v and re.match(r"(?i)https?://", html.unescape(v)): out.add(host_of(html.unescape(v)))
    return {x for x in out if x and x != own}
def swap_host(h, hosts, own_base):
    """Replace absolute URLs on any of `hosts` by the same path on own_base. Plain-text matches only inside URLs (scheme required)."""
    if not hosts: return h
    rx = re.compile(r"https?:(?:\\?/){2}(?:www\.)?(?:%s)(?=[/\"'?#\s<\\]|$)" % "|".join(re.escape(x) for x in sorted(hosts, key=len, reverse=True)), re.I)
    ob = own_base.rstrip("/")
    return rx.sub(lambda m: ob.replace("/", "\\/") if "\\/" in m.group(0) else ob, h)
def strip_rating_markup(h):
    """Remove Rating / Review structured data (JSON-LD and microdata attributes) from a page that is about to be published."""
    h = LDJSON_TAG.sub("", h)
    return RATING_ATTR.sub("", h)
def pin_post_urls(h, url, own_base, own_host, aliases=(), og_image=None):
    """Make every self-address in a new post page the post's own URL on the site's real domain, never the template page's (maybe foreign) address.
    Returns the new HTML. Canonical, og:url and twitter:url = url; hreflang copies of the template are removed; JSON-LD of the template is removed;
    any other absolute URL on a foreign / alias host is moved to own_base."""
    hosts = foreign_hosts(h, own_host, aliases)
    h = HREFLANG_TAG.sub("", h); h = swap_host(h, hosts, own_base)
    can = f'<link rel="canonical" href="{_esc(url)}">'
    h = CANON_TAG.sub("", h); h = _into_head(h, can)
    h = _put_meta(h, "property", "og:url", url, add=True)
    if _meta_rx("name", "twitter:url").search(h): h = _put_meta(h, "name", "twitter:url", url, add=False)
    if og_image and _meta_rx("property", "og:image").search(h): h = _put_meta(h, "property", "og:image", og_image, add=False)
    return h
def post_jsonld(p, url, date, img=None, modified=None):
    """BlogPosting data for a new post. url / @id / mainEntityOfPage all point at the post itself. Never carries rating or review data."""
    ld = {"@context": "https://schema.org", "@type": "BlogPosting", "headline": (p.get("title") or "")[:110], "datePublished": date, "dateModified": max(date, modified or date),
          "url": url, "mainEntityOfPage": {"@type": "WebPage", "@id": url}, **({"image": img} if img else {})}
    if _bad_schema(ld): raise RuntimeError("Rating or Review schema is not allowed")
    return ld
def check_post_page(h, url, own_host, aliases=()):
    """Final guard on a built post page. Returns a list of plain problems (empty = fine)."""
    bad = []; own = bare_host(own_host)
    cans = [_attr(m.group(0), "href") for m in CANON_TAG.finditer(h)]
    if len(cans) != 1 or html.unescape(cans[0] or "") != url: bad.append(f"the page address in the page head is {cans or 'missing'}, not {url}")
    og = [_attr(m.group(0), "content") for m in _meta_rx("property", "og:url").finditer(h)]
    if len(og) != 1 or html.unescape(og[0] or "") != url: bad.append(f"og:url is {og or 'missing'}, not {url}")
    lds = [m.group(0) for m in LDJSON_TAG.finditer(h)]
    for x in lds:
        inner = re.sub(r"^<script[^>]*>|</script>\s*$", "", x, flags=re.S | re.I)
        try: d = json.loads(inner)
        except ValueError: bad.append("structured data is not valid JSON"); continue
        if _bad_schema(d): bad.append("structured data has rating or review data")
        for s in _strings_of(d):
            if re.match(r"(?i)https?://", s) and host_of(s) in {bare_host(a) for a in aliases} and host_of(s) != own: bad.append(f"structured data points at another site: {s}")
    for a in {bare_host(x) for x in aliases if x} - {own}:
        if re.search(r"https?:(?:\\?/){2}(?:www\.)?" + re.escape(a), h, re.I): bad.append(f"the page still mentions the other address {a}")
    if RATING_ATTR.search(h): bad.append("page markup has rating or review data")
    return bad
def _strings_of(o):
    if isinstance(o, str): yield o
    elif isinstance(o, dict):
        for v in o.values(): yield from _strings_of(v)
    elif isinstance(o, list):
        for v in o: yield from _strings_of(v)


# ---------- blog list: find the card(s) of one post (pure, tested without a server) ----------
CARD_CLASSES = {"sab-card", "blog-card", "pc"}      # every card design used so far; the site's current card_html adds its own class
_TOK = re.compile(r"""<!--.*?-->|<\?.*?\?>|<(script|style)\b.*?</\1\s*>|<(/?)([a-zA-Z][\w-]*)((?:"[^"]*"|'[^']*'|[^'">])*)>""", re.S | re.I)
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
def _tree(h):
    """Flat list of elements {tag, attrs, start, end, up}. Forgiving about missing end tags; comments, PHP, scripts and styles are skipped."""
    out, stack = [], []
    for m in _TOK.finditer(h):
        if not m.group(3): continue
        tag = m.group(3).lower()
        if not m.group(2):
            el = {"tag": tag, "attrs": m.group(4), "start": m.start(), "end": None, "up": stack[-1] if stack else None}; out.append(el)
            if tag in _VOID or m.group(4).rstrip().endswith("/"): el["end"] = m.end()
            else: stack.append(el)
        elif any(e["tag"] == tag for e in stack):
            while stack:
                e = stack.pop()
                if e["tag"] == tag: e["end"] = m.end(); break
                e["end"] = m.start()      # its end tag is missing
    for e in stack: e["end"] = len(h)
    return out
def _classes(el): return set((_attr("<x " + el["attrs"] + ">", "class") or "").split())
def _ups(el):
    while el: yield el; el = el["up"]
def find_cards(h, is_post, extra_classes=()):
    """-> ([(start, end)] of the cards that link to the post, True if the post is linked somewhere in the page body outside a card we recognise).
    is_post(href) says whether a link goes to the post. Links in the menu, header or footer do not count."""
    names = CARD_CLASSES | set(extra_classes); els = _tree(h); links = [e for e in els if e["tag"] == "a"]; href = lambda e: _attr("<a " + e["attrs"] + ">", "href") or ""
    spans, loose = set(), False
    for a in links:
        if not is_post(href(a)): continue
        ups = list(_ups(a))
        if any(e["tag"] in ("nav", "header", "footer") and not (_classes(e) & names) for e in ups) and not any(_classes(e) & names for e in ups): continue
        card = next((e for e in ups if _classes(e) & names), None)
        if card is None:      # an unknown design: an <article> that links to this post and to nothing else is its card
            art = next((e for e in ups if e["tag"] == "article"), None)
            if art and all(is_post(href(x)) for x in links if art["start"] <= x["start"] < art["end"]): card = art
        if card and card["end"]: spans.add((card["start"], card["end"]))
        else: loose = True
    return sorted(x for x in spans if not any(y != x and y[0] <= x[0] and x[1] <= y[1] for y in spans)), loose
def put_card(h, card, is_post, extra_classes=()):
    """Swap the post's card for the new one, in the same place (extra copies go). (new_html, 'replaced' | 'listed' | 'missing')."""
    spans, loose = find_cards(h, is_post, extra_classes)
    if not spans: return h, "listed" if loose else "missing"
    for n, (a, b) in reversed(list(enumerate(spans))):
        h = h[:a] + (card + h[b:] if n == 0 else re.sub(r"^[ \t]*\r?\n?", "", h[b:], count=1))
    return h, "replaced"


# ---------- redirects in .htaccess (pure): one marked block at the top, one rule per redirect, nothing else in the file is touched ----------
HT_BEGIN, HT_END = "# BEGIN SEO TOOL REDIRECTS (made by the SEO tool, use the dashboard to undo)", "# END SEO TOOL REDIRECTS"
HT_BLOCK = re.compile(re.escape(HT_BEGIN) + r"\r?\n(.*?)" + re.escape(HT_END) + r"\r?\n?", re.S)
HT_RULE = re.compile(r"# sab:(\d+)\r?\nRewriteRule \^(\S+)/\?\$ (\S+) \[R=301,L\]\r?\n")
def ht_rules(t): m = HT_BLOCK.search(t); return [(int(a), "/" + re.sub(r"\\(.)", r"\1", b), c) for a, b, c in HT_RULE.findall(m.group(1))] if m else []
def _ht_write(t, rules):
    rest = HT_BLOCK.sub("", t, count=1)
    if not rules: return rest
    return HT_BEGIN + "\n<IfModule mod_rewrite.c>\nRewriteEngine On\n" + "".join(f"# sab:{i}\nRewriteRule ^{re.escape(p.strip('/'))}/?$ {to} [R=301,L]\n" for i, p, to in rules) + "</IfModule>\n" + HT_END + "\n" + rest
def ht_add(t, mid, path, to):
    if not re.fullmatch(r"/[A-Za-z0-9/_.~-]+", path) or not path.strip("/") or not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::\d+)?/[A-Za-z0-9/_.~%-]*", to): raise RuntimeError("this address cannot be redirected automatically")
    rules = ht_rules(t); key = lambda p: p.strip("/").lower()
    if any(key(p) == key(path) for _, p, _ in rules): raise RuntimeError("there is already a redirect for this address")
    if key(urlparse(to).path) == key(path) or any(key(urlparse(x).path) == key(path) for _, _, x in rules) or any(key(p) == key(urlparse(to).path) for _, p, _ in rules): raise RuntimeError("this redirect would run into another redirect")
    return _ht_write(t, rules + [(mid, path, to)])
def ht_remove(t, mid):
    rules = ht_rules(t); left = [r for r in rules if r[0] != int(mid)]
    if len(left) == len(rules): raise RuntimeError("the redirect was not found in the file (already removed?)")
    return _ht_write(t, left)

# ---------- the client ----------
class Static(WP):
    static = True
    def __init__(self, site):
        self.site = site; self.base = site["wp_base"].rstrip("/"); self.auth = None; self.api = ""; self.host = urlparse(self.base).netloc.lower()
        p = site.get("secrets_prefix") or site["id"].upper()
        h, u, pw = secret(f"{p}_FTP_HOST"), secret(f"{p}_FTP_USER"), secret(f"{p}_FTP_PASSWORD")
        if not (h and u and pw): raise RuntimeError(f"Add the GitHub secrets {p}_FTP_HOST, {p}_FTP_USER and {p}_FTP_PASSWORD for this site")
        rt = site.get("ftp_root")   # "" or "/" means the FTP user is already inside the web root
        self.root = "/" + ("public_html" if rt is None else rt).strip("/").strip("."); self.r = Remote(site.get("ftp_protocol") or "ftp", h, u, pw, site.get("ftp_port")); self._on = False
        dom = bare_host((site.get("domain") or "").replace("https://", "").replace("http://", "").split("/")[0])
        # a new post's own address always uses the site's real domain (site.domain), even if wp_base or the template page point somewhere else
        self.public_base = self.base if (not dom or bare_host(self.host) == dom) else "https://" + dom
        self.urls = {}; self.blog = (site.get("blog_path") or "blog").strip("/")
        self.aliases = {re.sub(r"^www\.", "", a.strip().lower()) for a in re.split(r"[,\s]+", site.get("host_aliases") or "") if a.strip()}
        self.layout = "file" if site.get("post_layout") == "file" else "dir"; self.ext = re.sub(r"[^a-z0-9]", "", (site.get("post_ext") or "html").lower()) or "html"
    def _rem(self):
        if not self._on: self.r.connect(); self._on = True
        return self.r
    def reset(self):
        """Start with a new connection at the next call (used after a failed upload)."""
        self._on = False
        if hasattr(self.r, "drop"): self.r.drop()
    # -- mapping between a page URL, an id and a file
    @staticmethod
    def pid(url): return zlib.crc32(("/" + urlparse(url).path.strip("/")).lower().encode())
    def _reg(self, url): p = self.pid(url); self.urls[p] = url; return p
    def _file(self, url):
        r = self._rem(); path = urlparse(url).path; seg = path.strip("/")
        cands = [f"{seg}/index.html", f"{seg}/index.htm", f"{seg}/index.php"] if (path.endswith("/") or not seg or "." not in posixpath.basename(seg)) else []
        cands += [seg] if seg and "." in posixpath.basename(seg) else [seg + ".html", seg + ".php", seg + ".htm"] if seg else []
        if not seg: cands = ["index.html", "index.htm", "index.php"]
        for c in cands:
            f = posixpath.join(self.root, c); d = r.read(f)
            if d is not None: return f, d
        raise RuntimeError(f"Could not find the file for {url} under {self.root} on the server (check the web-root folder).")
    def _url_of(self, pid):
        if pid not in self.urls: self.all_ids()
        if pid not in self.urls:   # not in the sitemap (or the sitemap lists another domain): look at the files on the server itself
            walked = self._walk()
            for u in walked: self._reg(u)
            if pid not in self.urls:
                why = getattr(self._rem(), "last_error", None)
                raise RuntimeError(f"page not found in the site's sitemap, and not among the {len(walked)} page file(s) found on the server under {self.root}. "
                                   + (("Could not list the FTP folder (" + why + ")." if why else "The FTP folder has no pages: check the site setting ftp_root.") if not walked else "Check that the page file exists there."))
        return self.urls[pid]
    @staticmethod
    def _dec(b):
        try: return b.decode("utf-8"), "utf-8"
        except UnicodeDecodeError: return b.decode("latin-1"), "latin-1"
    def _load(self, pid):
        url = self._url_of(pid); f, b = self._file(url); h, enc = self._dec(b); return url, f, h, enc
    def _save(self, f, h, enc, orig_bytes, mid):
        r = self._rem(); r.write(posixpath.join(self.root, ".sab", f"{mid}.bak"), orig_bytes); r.write(f, h.encode(enc, "replace"))
    # -- read side
    def live(self, url):
        h = requests.get(url, params={"nc": os.urandom(3).hex()}, timeout=30, headers=UA).text
        g = lambda rx: (re.search(rx, h, re.S | re.I) or [None, ""])[1].strip()
        clean = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
        t = get_tags(h); meta = (re.search(r'content=["\'](.*?)["\']', t["meta"] or "", re.S) or [None, ""])[1]
        h2 = [clean(x) for x in re.findall(r"<h2[^>]*>(.*?)</h2>", h, re.S | re.I)]
        return {"title": html.unescape(g(r"<title[^>]*>(.*?)</title>")), "meta": html.unescape(meta), "h1": clean(g(r"<h1[^>]*>(.*?)</h1>")), "h2": [x for x in h2 if x][:25], "post_id": str(self._reg(url))}
    def modified(self, url):
        try:
            lm = requests.head(url, timeout=20, allow_redirects=True, headers=UA).headers.get("Last-Modified")
            if lm:
                import email.utils; return email.utils.parsedate_to_datetime(lm).astimezone(dt.timezone.utc).isoformat()
        except Exception: pass
        return None
    def all_ids(self):
        seen, queue, out = set(), [self.base + "/sitemap.xml"], []
        while queue and len(seen) < 40:
            sm = queue.pop(0)
            if sm in seen: continue
            seen.add(sm)
            try: x = requests.get(sm, timeout=30, headers=UA).text
            except requests.RequestException: continue
            for loc in re.findall(r"<loc>\s*(.*?)\s*</loc>", x, re.S):
                loc = html.unescape(loc)
                if loc.endswith(".xml"): queue.append(loc)
                elif re.search(r"\.(jpg|jpeg|png|webp|gif|pdf|svg)$", loc, re.I): continue
                elif urlparse(loc).netloc.lower().replace("www.", "") == self.host.replace("www.", ""): out.append(loc)
                elif urlparse(loc).netloc.lower().replace("www.", "") in self.aliases:   # sitemap still lists an old / alias domain: same files, so map the path onto this site
                    u = urlparse(loc); out.append(self.base + u.path + (("?" + u.query) if u.query else ""))
        if not out: out = self._walk()
        return [self._reg(u) for u in dict.fromkeys(out)]
    def _walk(self, d=None, depth=0):
        r = self._rem(); d = d or self.root; out = []
        for n, isd in r.listdir(d):
            if n.startswith(".") or depth > 4: continue
            if isd: out += self._walk(posixpath.join(d, n), depth + 1)
            elif re.search(r"\.(html?|php)$", n, re.I):
                rel = posixpath.relpath(posixpath.join(d, n), self.root); out.append(self.base + "/" + re.sub(r"(^|/)index\.(html?|php)$", "", rel).rstrip("/") + ("/" if rel.endswith(("index.html", "index.htm", "index.php")) else ""))
        return out
    def audit(self, pid):
        url = self._url_of(pid); h = requests.get(url, params={"nc": os.urandom(3).hex()}, timeout=30, headers=UA).text
        from bs4 import BeautifulSoup
        s = BeautifulSoup(h, "html.parser"); sch = []
        for x in s.find_all("script", type="application/ld+json"):
            try: d = json.loads(x.string or ""); sch.append({"valid": True, "has_aggregate_rating": "aggregaterating" in json.dumps(d).lower()})
            except ValueError: sch.append({"valid": False, "has_aggregate_rating": False})
        for t in s(["script", "style", "noscript"]): t.decompose()
        text = re.sub(r"\s+", " ", s.get_text(" ")); imgs = s.find_all("img")
        return {"url": url, "h1": len(s.find_all("h1")), "h2": len(s.find_all("h2")), "h3": len(s.find_all("h3")), "words": len(text.split()), "images": len(imgs),
                "images_no_alt": sum(1 for i in imgs if not (i.get("alt") or "").strip()), "risky_claims": sorted({m.group(0).lower() for m in RISKY.finditer(text)}), "schema": sch}
    # -- write side
    def set_seo(self, pid, title, meta):
        url, f, h, enc = self._load(pid); orig = h.encode(enc, "replace"); old, new = new_seo(h, title, meta); mid = new_id()
        self._save(f, new, enc, orig, mid); self._rem().write(posixpath.join(self.root, ".sab", f"{mid}.json"), json.dumps({"pid": pid, "tags": old}).encode())
        return {"backup_id": mid}
    def rollback(self, pid, backup_id):
        url, f, h, enc = self._load(pid); b = self._rem().read(posixpath.join(self.root, ".sab", f"{int(backup_id)}.json"))
        if b is None: raise RuntimeError("backup not found on the server")
        self._save(f, put_tags(h, json.loads(b)["tags"]), enc, h.encode(enc, "replace"), new_id()); return {"ok": True}
    def add_mod(self, pid, kind, data):
        url, f, h, enc = self._load(pid); orig = h.encode(enc, "replace"); mid = new_id()
        if kind == "schema": new = add_schema(h, mid, data["json_ld"])
        elif kind == "link": new = add_link(h, mid, data["anchor"], data["url"], self.host)
        elif kind == "alt":
            from .onpage import check_alt
            bad = [f"{i.get('src')}: {'; '.join(e)}" for i in data["items"] if (e := check_alt(i.get("alt"), self.site))]
            if bad: raise RuntimeError("alt text rejected: " + " | ".join(bad)[:300])
            new, pairs = add_alt(h, mid, data["items"])
            self._save(f, new, enc, orig, mid); self._rem().write(posixpath.join(self.root, ".sab", f"{mid}.alt.json"), json.dumps(pairs).encode())
            return {"mod_id": mid, "changed": len(pairs)}
        elif kind == "section":
            from .content import lint
            probs = lint(data["html"], self.site.get("banned_terms") or [], self.site.get("profile") == "medical")
            if probs: raise RuntimeError("section rejected: " + "; ".join(probs[:3]))
            if re.search(r'<a\b[^>]*href=["\']https?://(?!%s)' % re.escape(self.host.replace("www.", "")), data["html"], re.I): raise RuntimeError("links to other sites are not allowed")
            new = add_section(h, mid, data["html"], data.get("position") or "before_faq")
        else: raise RuntimeError("unknown change kind " + kind)
        self._save(f, new, enc, orig, mid); return {"mod_id": mid}
    def rollback_mod(self, pid, mod_id):
        url, f, h, enc = self._load(pid); aj = self._rem().read(posixpath.join(self.root, ".sab", f"{int(mod_id)}.alt.json"))
        new, changed = revert_alt(h, json.loads(aj)) if aj is not None else remove_mod(h, int(mod_id))
        if not changed: raise RuntimeError("the change was not found in the file (already removed?)")
        self._save(f, new, enc, h.encode(enc, "replace"), new_id()); return {"ok": True}
    # -- redirects: .htaccess, only where the server reads it; the site is checked right after and the old file comes back when anything looks wrong
    def _ht(self): return posixpath.join(self.root, ".htaccess")
    def redirects_ok(self):
        if not hasattr(self, "_ht_ok"):
            self._ht_ok = False
            if not urlparse(self.base).path.strip("/"):
                try: self._ht_ok = self._rem().read(self._ht()) is not None or bool(re.search(r"(?i)apache|litespeed", requests.get(self.base + "/", timeout=30, headers=UA).headers.get("Server") or ""))
                except Exception: pass
        return self._ht_ok
    def _loads(self, url):
        for k in range(3):
            try:
                if requests.get(url, params={"nc": os.urandom(3).hex()}, timeout=30, headers=UA).status_code == 200: return True
            except requests.RequestException: pass
            if k < 2: time.sleep(float(os.environ.get("HT_WAIT", "2")))
        return False
    def _ht_change(self, make, pages):
        """Write a new .htaccess and make sure that the site still answers; otherwise the old one is put back and checked."""
        f = self._ht(); old = self._rem().read(f); mid = new_id(); new = make((old or b"").decode("latin-1"), mid).encode("latin-1")
        bad = next((u for u in pages if not self._loads(u)), None)
        if bad: raise RuntimeError(f"{bad} does not load right now, so nothing was changed")
        if old is not None: self._rem().write(posixpath.join(self.root, ".sab", f"{mid}.htaccess.bak"), old)
        def back():
            for k in range(3):
                try: self._rem().write(f, old) if old is not None else self._rem().delete(f); return
                except Exception:
                    if k == 2: raise
                    self.reset()
        try: self._rem().write(f, new); fine = all(self._loads(u) for u in pages)
        except Exception as e:
            back(); raise RuntimeError(f"the redirect file could not be saved, the old one is back: {str(e)[:120]}")
        if not fine:
            back(); ok = self._loads(pages[0])
            raise RuntimeError("the website did not answer after the redirect was added. The old file was put back" + (" and the website works." if ok else ", but the website still does not answer. Please check it now."))
        return {"mod_id": mid}
    def add_redirect(self, data): return self._ht_change(lambda t, mid: ht_add(t, mid, data["from"], data["to"]), [self.base + "/", data["to"]])
    def remove_redirect(self, rid): self._ht_change(lambda t, mid: ht_remove(t, rid), [self.base + "/"]); return {"ok": True}
    # -- blog posts
    def upload_image(self, data, name):
        path = posixpath.join(self.root, self.blog, "images", name); self._rem().write(path, data); return f"{self.public_base}/{self.blog}/images/{name}"

    # -- blog posts: build a page from one of the site's own pages (its header, footer and styles), upload it, list it
    def _template(self):
        url = self.site.get("template_url")
        if not url:
            self.all_ids(); c = [u for u in self.urls.values() if f"/{self.blog}/" in u and u.rstrip("/").split("/")[-1] != self.blog]
            url = c[0] if c else self.base + "/"
        if self.site.get("template_mode") == "rendered":   # PHP pages built from include files: take what the browser gets
            r = requests.get(url, timeout=30, headers=UA); r.raise_for_status(); h = r.text
        else: f, b = self._file(url); h = self._dec(b)[0]
        return url, re.sub(r"<!--sab:(\d+)-->.*?<!--/sab:\1-->", "", h, flags=re.S)
    def build_post_page(self, p, url):
        turl, h = self._template(); own_netloc = urlparse(self.public_base).netloc; hosts = foreign_hosts(h, own_netloc, self.aliases)
        def root_rel(m):
            v = m.group(2); u = urlparse(urljoin(turl, v)); return m.group(1) + u.path + (("?" + u.query) if u.query else "") + m.group(3)
        h = re.sub(r"""(\b(?:href|src)=["'])(?!https?:|//|/|#|mailto:|tel:|data:|javascript:)([^"']+)(["'])""", root_rel, h, flags=re.I)
        imgs = p.get("images") or []; date = (p.get("published_at") or dt.datetime.now(dt.timezone.utc).isoformat())[:10]
        hero = f'<img src="{_esc(imgs[0]["url"])}" alt="{_esc(imgs[0].get("alt") or p["title"])}" width="{imgs[0].get("w", 1536)}" height="{imgs[0].get("h", 1024)}" style="max-width:100%;height:auto">' if imgs and imgs[0]["url"] not in p["html"] else ""
        rev = f'<p class="sab-meta">Medically reviewed by {_esc(self.site["reviewer_name"])}</p>' if p.get("doctor_confirmed") is True and self.site.get("reviewer_name") else ""   # only when a doctor really read it; the owner's approval is not a doctor's review
        try: shown = dt.date.fromisoformat(date).strftime("%d %B %Y").lstrip("0")
        except ValueError: shown = date
        css = '<style>:where(.sab-meta){display:inline-block;color:#5b6470;font-size:.92rem;margin:.25rem 1rem .6rem 0}</style>'
        inner = f'{css}<article class="sab-post"><h1>{_esc(p["title"])}</h1><p class="sab-meta">Published {shown}</p>{rev}{hero}{p["html"]}</article>'
        m = re.search(r"<!--SAB-CONTENT-->.*?<!--/SAB-CONTENT-->", h, re.S)
        if m: h = h[:m.start()] + "<!--SAB-CONTENT-->" + inner + "<!--/SAB-CONTENT-->" + h[m.end():]
        else:
            m = re.search(r"(<main\b[^>]*>).*?(</main>)", h, re.S | re.I)
            if not m:
                # A full landing page as template (no <main>): keep only its header, footer and head, and put the post in its own section between them.
                # Taking the first <article> here would drop the post inside one of the page's cards.
                hd = re.search(r"</header>", h, re.I); ft = re.search(r"<footer\b", h, re.I)
                if hd and ft and hd.end() < ft.start():
                    h = h[:hd.end()] + '<main class="sab-main"><section class="sec"><div class="wrap prose">' + inner + "</div></section></main>" + h[ft.start():]
                    m = True
            if m is True: pass
            elif not (m := m or re.search(r"(<article\b[^>]*>).*?(</article>)", h, re.S | re.I)): raise RuntimeError(f"The template page {turl} has no <main> or <article>. Put <!--SAB-CONTENT--><!--/SAB-CONTENT--> where post text should go, or set another template page for this site.")
            else: h = h[:m.start()] + m.group(1) + inner + m.group(2) + h[m.end():]
        meta = p.get("meta_description") or ""; title = p.get("meta_title") or p["title"]; _, h = new_seo(h, title, meta)
        if not TITLE.search(h): h = _into_head(h, f"<title>{_esc(title)}</title>")
        h = _put_meta(h, "name", "robots", "index,follow,max-image-preview:large", add=True)   # a template page may be noindex; a published post never is
        h = strip_rating_markup(h)   # template JSON-LD and Review / Rating microdata never reach a new post
        h = pin_post_urls(h, url, self.public_base, own_netloc, hosts, imgs[0]["url"] if imgs else None)
        h = _into_head(h, '<script type="application/ld+json">' + json.dumps(post_jsonld(p, url, date, imgs[0]["url"] if imgs else None, dt.datetime.now(dt.timezone.utc).date().isoformat()), ensure_ascii=False).replace("</", "<\\/") + "</script>")
        bad = check_post_page(h, url, own_netloc, hosts)
        if bad: raise RuntimeError("The new page was not uploaded because its addresses are wrong: " + "; ".join(bad[:3]))
        return h
    def post_target(self, slug):
        """(public URL, file path under the web root) of a post, following post_layout and post_ext."""
        if self.layout == "file": return f"{self.public_base}/{self.blog}/{slug}.{self.ext}", posixpath.join(self.root, self.blog, f"{slug}.{self.ext}")
        return f"{self.public_base}/{self.blog}/{slug}/", posixpath.join(self.root, self.blog, slug, f"index.{self.ext}")
    def _blog_index(self):
        """(path, bytes) of the blog list page: site column blog_index, else index.html / index.php / index.htm in the blog folder; (None, None) if none."""
        r = self._rem(); bi = self.site.get("blog_index")
        for n in ([bi] if bi else ["index.html", "index.php", "index.htm"]):
            # a name starting with "/" is relative to the web root (e.g. "/blog.html"); otherwise it is inside the blog folder
            f = posixpath.normpath(posixpath.join(self.root, n.lstrip("/"))) if n.startswith("/") else posixpath.join(self.root, self.blog, n); b = r.read(f)
            if b is not None: return f, b
        return None, None
    def _card(self, p, url):
        """HTML of the blog-list card for a post. Site column card_html (placeholders {url} {title} {desc} {img} {date} {read} {cat}) matches the site's own card design; default is a plain card."""
        imgs = p.get("images") or []; img = imgs[0]["url"] if imgs else (self.site.get("default_image") or "")
        words = count_words(plain(p.get("html"))); d = (p.get("published_at") or dt.datetime.now(dt.timezone.utc).isoformat())[:10]
        try: date = dt.date.fromisoformat(d).strftime("%d %b %Y")
        except ValueError: date = d
        vals = {"{url}": _esc(url), "{title}": _esc(p["title"]), "{desc}": _esc(p.get("meta_description") or ""), "{img}": _esc(img), "{date}": date,
                "{read}": f"{max(1, round(words / 200))} min read", "{cat}": _esc(p.get("category") or self.site.get("default_category") or "Guide")}
        tpl = self.site.get("card_html") or '<article class="sab-card"><h3><a href="{url}">{title}</a></h3><p class="sab-meta">{date} \u00b7 {read}</p><p>{desc}</p></article>'
        for k, v in vals.items(): tpl = tpl.replace(k, v)
        return re.sub(r'<img\b[^>]*\bsrc=""[^>]*>', "", tpl)
    @staticmethod
    def _drop_placeholder(t, title):
        """Remove a placeholder card (<article ... data-sab-placeholder ...>) whose heading is this post's title, so the real card replaces it."""
        want = re.sub(r"\W+", " ", html.unescape(title)).strip().lower()
        def f(m):
            h = re.search(r"<h3[^>]*>(.*?)</h3>", m.group(0), re.S | re.I)
            return "" if h and re.sub(r"\W+", " ", html.unescape(re.sub(r"<[^>]+>", "", h.group(1)))).strip().lower() == want else m.group(0)
        return re.sub(r"<article\b[^>]*data-sab-placeholder[^>]*>.*?</article>\s*", f, t, flags=re.S | re.I)
    def _is_post(self, url, page=None):
        """A test for links: does this href (absolute, www or not, old domain, or relative to `page`) go to `url`?"""
        own = {host_of(self.public_base), host_of(self.base), host_of(url)} | {bare_host(x) for x in self.aliases}; path = lambda u: re.sub(r"/index\.(html?|php)$", "/", urlparse(u).path).rstrip("/").lower() or "/"
        def f(href):
            href = html.unescape(href or "").strip()
            if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:", "<?")): return False
            u = urljoin(page or self.public_base + "/", href); return host_of(u) in own and path(u) == path(url)
        return f
    def _live_target(self, p):
        """(url, path) to write. A post that is already live stays at its address, even if the slug or the layout setting changed since then."""
        url, path = self.post_target(p["slug"]); old = p.get("publish_url")
        if old and not self._is_post(url)(old):
            try: f, _ = self._file(old)
            except RuntimeError: return url, path      # the old file is gone: use the normal address
            return self.public_base + urlparse(old).path, f
        return url, path
    def first_published(self, p):
        """Date (YYYY-MM-DD) printed on the live page of this post, or None. Used when the database no longer has it."""
        try:
            b = self._rem().read(self._live_target(p)[1]); m = re.search(r'"datePublished"\s*:\s*"(\d{4}-\d{2}-\d{2})', self._dec(b)[0]) if b else None
            return m.group(1) if m else None
        except Exception: return None
    def _add_to_sitemap(self, url):
        r = self._rem(); f = posixpath.join(self.root, "sitemap.xml"); sm = r.read(f); today = str(dt.date.today())
        if sm is None: return "no sitemap.xml found"
        t, enc = self._dec(sm); same = self._is_post(url)
        for m in re.finditer(r"<url>(?:(?!</url>).)*?<loc>\s*(.*?)\s*</loc>.*?</url>", t, re.S):
            if not same(m.group(1)): continue
            new = re.sub(r"<lastmod>.*?</lastmod>", f"<lastmod>{today}</lastmod>", m.group(0), count=1, flags=re.S)      # listed already: only its date changes
            if new != m.group(0): r.write(f, (t[:m.start()] + new + t[m.end():]).encode(enc, "replace"))
            return None
        if "</urlset>" not in t: return "sitemap.xml is an index file, so the post was not added to it"
        r.write(f, t.replace("</urlset>", f"  <url><loc>{_esc(url)}</loc><lastmod>{today}</lastmod></url>\n</urlset>", 1).encode(enc, "replace"))
    def _add_to_blog(self, p, url):
        r = self._rem(); ix, b = self._blog_index()
        if b is None: return "no blog index page found"
        t, enc = self._dec(b); mark = "<!--SAB-POSTS-->"; card = self._card(p, url); root = _tree(card)[:1]
        own = [c for c in (_attr("<x " + root[0]["attrs"] + ">", "class") or "").split()[:1]] if root else []
        page = self.public_base + "/" + posixpath.relpath(ix, self.root); new, how = put_card(self._drop_placeholder(t, p["title"]), card, self._is_post(url, page), own)
        if how == "missing":
            if mark not in t: return "blog index not updated: put <!--SAB-POSTS--> in the blog index page where the list should start"
            new = new.replace(mark, mark + "\n" + card, 1)
        if new != t:
            if how == "replaced": r.write(posixpath.join(self.root, ".sab", f"{new_id()}.bak"), b)
            r.write(ix, new.encode(enc, "xmlcharrefreplace"))
        if how == "listed": return "the blog list already links to this post in its own design, so its entry was not changed"
    def publish_post(self, p):
        """Upload the finished page, list it in sitemap.xml and in the blog list. Returns (url, notes).
        Publishing a live post again (p['publish_url'] is set) writes over the same page, swaps its card for the current design and never adds a second entry.
        p['published_at'] is the date shown on the page, the card and in the structured data."""
        url, path = self._live_target(p)
        self._rem().write(path, self.build_post_page(p, url).encode("utf-8"))
        return url, [n for n in (self._add_to_sitemap(url), self._add_to_blog(p, url)) if n]
