"""The newer fix types of the website agent: social_tags, headings_fix, schema_add, link_fix, link_add, redirect_add, noindex_add (and the canonical of a duplicate page).
Everything here is decided by rules from what is really on the page, on the site's other pages or saved for the site. No model is asked, so nothing can be invented.
A fix = {fix_type, target_url, before, after (both plain text for the owner), data (exact change for the machine), rationale, confidence, evidence, source}.
`data` is applied by edit() on plain HTML sites and by the WordPress plugin (kind 'tech', the same rules in PHP) on WordPress; verify() reads the live page afterwards.
technical_fixer.py decides risk and approval, stores and applies; this file never writes anywhere."""
import datetime as dt, html, json, os, re
from urllib.parse import unquote, urljoin, urlparse
from . import tech_audit as TA

TYPES = ("social_tags", "headings_fix", "schema_add", "link_fix", "link_add", "redirect_add", "noindex_add")
UPGRADE = {"status_4xx", "redirect_chain", "redirect_temp"}                      # shown as steps by default; a redirect is suggested when the right page is clear
MANUAL_IF_NONE = UPGRADE | {"h1_missing", "h1_multiple", "heading_skip", "broken_link", "link_redirects", "orphan", "duplicate_page", "utility_page"}
CITIES = {"gurgaon", "gurugram", "delhi", "noida", "mumbai", "bangalore", "bengaluru", "pune", "hyderabad", "chennai", "kolkata", "jaipur", "chandigarh", "lucknow", "ahmedabad"}
STOP = {"a", "an", "and", "at", "by", "for", "from", "how", "in", "is", "of", "on", "or", "our", "the", "to", "vs", "what", "with", "your", "html", "php", "index", "page"}
UTILITY = re.compile(r"(?i)/(?:sample-page|hello-world|thank-?you|thanks|test(?:-page)?|elementor-\d+|coming-soon|cart|checkout|my-account)/?$|/(?:author|tag)/[^/]+/?$")
SAFE_PATH = re.compile(r"/[A-Za-z0-9/_.~-]+")
OG = ("og:title", "og:description", "og:image", "og:url", "og:type"); TW = ("twitter:card",)

clean = lambda s: re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or "")).replace("\xa0", " ")).strip()
low = lambda s: clean(s).lower()
bare = TA.bare
def words(s): return {w for w in re.findall(r"[a-z0-9]+", unquote(s or "").lower()) if w not in STOP}
def path_of(u): return urlparse(u).path or "/"
def is_home(u): return re.sub(r"/index\.\w+$", "/", path_of(u)).strip("/") == ""
def same(a, b):
    """Same address (www, http and #part do not matter)."""
    f = lambda u: (bare(urlparse(u).netloc), urlparse(u).path or "/", urlparse(u).query); return f(a) == f(b)
def like(a, b):
    """same(), and a slash at the end does not matter either."""
    f = lambda u: (bare(urlparse(u).netloc), (urlparse(u).path or "/").rstrip("/").lower()); return f(a) == f(b)
def soup_of(h):
    from bs4 import BeautifulSoup
    return BeautifulSoup(h, "html.parser")


# ---------------------------------------------------------------- what the agent knows about the whole site during one run (read once, when first needed)
class Env:
    def __init__(self, site_id, site, client=None):
        self.site_id, self.site, self.static = site_id, site, bool(getattr(client, "static", False)); self._st, self._pages = {}, {}; self._urls = self._clicks = self._nav = None; self.reads = 0
        self.base = (site.get("wp_base") or "https://" + str(site.get("domain") or "")).rstrip("/")
    @property
    def urls(self):
        if self._urls is None:
            try: self._urls = TA.read_sitemaps(self.base + "/", [], self.site)[0][:2000]
            except Exception: self._urls = []
        return self._urls
    def status(self, url):
        """(status code, final address, number of redirects); 0 = no answer."""
        k = url.split("#")[0]
        if k not in self._st:
            hops, r, loop, err = TA.follow(k); self._st[k] = (0, k, 0) if loop or not hops else (hops[-1][1], hops[-1][0], len(hops) - 1)
        return self._st[k]
    def page(self, url, most=25):
        """HTML of another page of the site, or ''. At most `most` pages are read in one run."""
        if url not in self._pages:
            if self.reads >= most: return ""
            self.reads += 1
            try: r = TA.http_get(url); self._pages[url] = r.text if r.status_code == 200 else ""
            except Exception: self._pages[url] = ""
        return self._pages[url]
    def clicks(self, url, days=90):
        """Google clicks of a page in the last days; None when the numbers of this site are not known (then nothing may be hidden from Google)."""
        if self._clicks is None:
            from .onpage import select_all
            try:
                rows = select_all("gsc_daily", max_rows=100000, site_id=f"eq.{self.site_id}", date=f"gte.{dt.date.today() - dt.timedelta(days=days)}", select="page,clicks", order="date.desc,page,device"); self._clicks = {}
                for r in rows: k = path_of(r["page"]).rstrip("/").lower(); self._clicks[k] = self._clicks.get(k, 0) + float(r.get("clicks") or 0)
            except Exception: self._clicks = {}
        return self._clicks.get(path_of(url).rstrip("/").lower(), 0) if self._clicks else None
    def important(self, url):
        """Home page, the owner's main pages, and everything the home page links to: never hidden, never pointed elsewhere."""
        if is_home(url): return True
        mp = self.site.get("money_pages") or []
        if isinstance(mp, str): mp = re.split(r"[\s,]+", mp)
        elif isinstance(mp, dict): mp = list(mp.values())
        if any(like(urljoin(self.base + "/", str(m.get("url") if isinstance(m, dict) else m)), url) for m in mp if m): return True
        if self._nav is None:
            h = self.page(self.base + "/", 999); self._nav = [urljoin(self.base + "/", a["href"]) for a in soup_of(h).find_all("a", href=True)] if h else None
        return self._nav is None or any(like(n, url) for n in self._nav)       # home page not readable = not sure = important


# ---------------------------------------------------------------- finding the page an old address belongs to
def best_match(url, urls):
    """The one page that clearly is what a missing address meant (same words in its name, only one candidate), or None. A different city or number is never a match."""
    last = lambda u: re.sub(r"\.(html?|php)$", "", path_of(u).rstrip("/").split("/")[-1]); stem = lambda u: {w[:-1] if len(w) > 4 and w.endswith("s") and not w.endswith("ss") else w for w in words(last(u))}; mine = stem(url); out = []
    if not mine: return None
    for u in urls:
        if like(u, url) or is_home(u) or "?" in u: continue
        w = stem(u); common, diff = mine & w, mine ^ w
        if not common or any(x in CITIES or x.isdigit() for x in diff): continue
        s = len(common) / len(mine | w)
        if last(u).lower() == last(url).lower() and len("".join(mine)) >= 6: s = 1.5
        elif len(common) < 2: continue
        out.append((s, u))
    out.sort(key=lambda x: -x[0])
    return out[0][1] if out and out[0][0] >= .6 and (len(out) == 1 or out[0][0] - out[1][0] >= .2) else None


# ---------------------------------------------------------------- headings
def headings(h):
    """[{level, text, nth (same level and text before it), start, end, main}] in page order; scripts and comments are skipped."""
    from .static import _tree, _ups
    out, seen = [], {}
    for e in _tree(h):
        if not re.fullmatch(r"h[1-6]", e["tag"]) or e["end"] is None: continue
        m = re.match(r"<h[1-6](?:\"[^\"]*\"|'[^']*'|[^'\">])*>(.*)</h[1-6]\s*>\s*$", h[e["start"]:e["end"]], re.S | re.I)
        if not m: continue
        t = low(m.group(1)); lv = int(e["tag"][1]); k = (lv, t); ups = [x["tag"] for x in _ups(e["up"])]
        out.append({"level": lv, "text": t, "shown": clean(m.group(1)), "nth": seen.get(k, 0), "start": e["start"], "end": e["end"],
                    "main": not ({"nav", "footer", "aside"} & set(ups)) and ("header" not in ups or bool({"main", "article"} & set(ups)))}); seen[k] = seen.get(k, 0) + 1
    return out
def skipped(hs):
    """Changes that close gaps (H2 followed by H4), keeping the outline. Only headings of the page's own content, after the H1."""
    mains = [x for x in hs if x["main"]]; i = next((n for n, x in enumerate(mains) if x["level"] == 1), None); out, stack = [], []
    if i is None: return []
    for x in mains[i:]:
        while stack and stack[-1][0] >= x["level"]: stack.pop()
        new = stack[-1][1] + 1 if stack else 1; stack.append((x["level"], new))
        if new < x["level"] and x["text"]: out.append((x, f"h{new}"))
    return out
def heading_changes(code, h, title):
    hs = headings(h); t = words(re.split(r"\s+[|–—-]\s+", title or "")[0]); fit = lambda x: len(words(x["text"]) & t) / max(1, len(t))
    if code == "heading_skip": return skipped(hs)
    if code == "h1_multiple":
        ones = [x for x in hs if x["level"] == 1]; keep = max([x for x in ones if x["text"]] or [None], key=lambda x: (x["main"], fit(x), -x["start"]) if x else 0)
        return [] if not keep or len(ones) < 2 else [(x, "h2" if x["text"] and x["main"] else "div") for x in ones if x is not keep]
    if code == "h1_missing":
        first = next((x for x in hs if x["main"] and x["text"]), None)
        return [(first, "h1")] if first and not any(x["level"] == 1 for x in hs) and t and fit(first) >= .5 else []
    return []


# ---------------------------------------------------------------- facts of one page
def missing_social(h):
    """Which social tags the page does not have (og:description only counts when there is a description to use)."""
    s = soup_of(h); names = {(m.get("property") or m.get("name") or "").lower() for m in s.find_all("meta") if (m.get("content") or "").strip()}
    d = s.find("meta", attrs={"name": re.compile("^description$", re.I)})
    return [n for n in OG + TW if n not in names and not (n == "og:description" and not (d and (d.get("content") or "").strip())) and not (n == "og:image" and not page_image(s, "https://x.invalid/"))]
def page_image(s, url):
    for a in ({"property": "og:image"}, {"name": "twitter:image"}):
        m = s.find("meta", attrs=a)
        if m and (m.get("content") or "").strip(): return urljoin(url, m["content"].strip())
    root = s.find("main") or s.find("article") or s.body or s
    for im in root.find_all("img"):
        src = next((im.get(a) for a in ("data-src", "data-lazy-src", "data-original") if im.get(a)), None) or im.get("src") or ""
        if not re.search(r"(?i)\.(jpe?g|png|webp)(\?|$)", src) or re.search(r"(?i)logo|icon|avatar|sprite|placeholder|pixel", src) or im.find_parent(["nav", "footer"]): continue
        try:
            if min(int(im.get("width") or 999), int(im.get("height") or 999)) < 200: continue
        except ValueError: pass
        return urljoin(url, src)
    return ""
def is_article(s, url):
    m = s.find("meta", attrs={"property": "og:type"})
    if m and (m.get("content") or "").strip().lower() == "article": return True
    return bool(s.find("meta", attrs={"property": "article:published_time"}) or (s.find("article") and re.search(r"(?i)/(blog|news|articles?|posts?)/[^/]+", path_of(url))))
def visible_text(h):
    s = soup_of(h)
    for x in s(["script", "style", "noscript", "template"]): x.decompose()
    return low(s.get_text(" "))

def social_data(ctx, env):
    s = soup_of(ctx["html"]); url = "https://" + urlparse(ctx["url"]).netloc + path_of(ctx["url"]); miss = missing_social(ctx["html"]); img = page_image(s, ctx["url"])
    if "og:image" in miss and (not img or env.status(img)[0] != 200): miss.remove("og:image"); img = "" if not s.find("meta", attrs={"property": "og:image"}) else img
    val = {"og:title": ctx["title"], "og:description": ctx["meta"], "og:image": img, "og:url": url, "og:type": "article" if is_article(s, ctx["url"]) else "website", "twitter:card": "summary_large_image" if img else "summary"}
    return [["name" if n.startswith("twitter") else "property", n, val[n]] for n in miss if val[n]] if ctx["title"] else []

PRICE = re.compile(r"(₹|€|£|\bINR\b|\bRs\.?|\bEUR\b|\bGBP\b|\bUSD\b|\bUS\$)\s?(\d{1,3}(?:[,\s]\d{2,3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)", re.I)
CUR = {"₹": "INR", "inr": "INR", "rs": "INR", "€": "EUR", "eur": "EUR", "£": "GBP", "gbp": "GBP", "usd": "USD", "us$": "USD"}
def faq_pairs(s):
    out = []
    for q in s.find_all(["summary", "dt", "h2", "h3", "h4", "h5"]):
        t = clean(q.get_text(" "))
        if not t.endswith("?") or not 8 <= len(t) <= 200 or q.find_parent(["nav", "footer", "form"]) or q.find_parent(attrs={"hidden": True}): continue
        if q.name == "summary": parts = [x for x in q.next_siblings]
        elif q.name == "dt": parts = [q.find_next_sibling("dd")]
        else:
            parts = []
            for x in q.next_siblings:
                if getattr(x, "name", None) and (re.fullmatch(r"h[1-6]", x.name) or x.find(re.compile(r"^h[1-6]$"))): break
                parts.append(x)
        a = clean(" ".join(x.get_text(" ") if getattr(x, "name", None) and x.name not in ("script", "style") else ("" if getattr(x, "name", None) else str(x)) for x in parts if x is not None and type(x).__name__ != "Comment"))
        if 20 <= len(a) <= 2000 and t.lower() not in {k.lower() for k, _ in out}: out.append((t, a))
    return out[:20] if len(out) >= 2 else []
def crumbs(s, url, base, h1):
    el = s.find(attrs={"aria-label": re.compile("breadcrumb", re.I)}) or s.find(class_=re.compile("breadcrumb", re.I)); out = []
    if el: out = [(clean(a.get_text(" ")), urljoin(url, a["href"])) for a in el.find_all("a", href=True) if clean(a.get_text(" ")) and bare(urlparse(urljoin(url, a["href"])).netloc) == bare(urlparse(url).netloc)]
    out = [x for x in out if not same(x[1], url)][:6] or [("Home", base + "/")]
    return out + [(h1, url)] if h1 else []
def schema_data(ctx, env):
    """JSON-LD made only from what the visitor can read on this page, plus the saved name, address and phone on the home page. Never ratings or reviews."""
    s = soup_of(ctx["html"]); url = "https://" + urlparse(ctx["url"]).netloc + path_of(ctx["url"]); h1, out, kinds = ctx["h1"], [], []; img = page_image(s, ctx["url"]); site = env.site
    for x in s.find_all("script"): x.extract()
    if is_home(url):
        n = site.get("nap"); n = n if isinstance(n, dict) else {}; name, phone, addr = (clean(str(n.get(k) or "")) for k in ("name", "phone", "address"))
        if name and phone and addr and not isinstance(n.get("address"), (dict, list)): out.append({"@type": "LocalBusiness", "name": name, "address": addr, "telephone": phone, "url": url}); kinds.append("your business (name, address, phone)")
    else:
        if is_article(s, ctx["url"]) and h1:
            pub = s.find("meta", attrs={"property": "article:published_time"}); tm = (s.find("article") or s).find("time", attrs={"datetime": True})
            d = str((pub and pub.get("content")) or (tm and tm["datetime"]) or "")[:10]; d = d if re.fullmatch(r"20\d\d-[01]\d-[0-3]\d", d) else ""
            au = s.find(attrs={"rel": "author"}); au = clean(au.get_text(" ")) if au else ""; au = au if 3 <= len(au) <= 60 and au.lower() not in ("admin", "administrator") else ""
            out.append({"@type": "BlogPosting" if "/blog/" in url.lower() else "Article", "headline": h1[:110], **({"datePublished": d} if d else {}), **({"author": {"@type": "Person", "name": au}} if au else {}),
                        **({"image": img} if img else {}), "mainEntityOfPage": url}); kinds.append("article")
        cur = s.find("meta", attrs={"property": "product:price:currency"}); amt = s.find("meta", attrs={"property": "product:price:amount"}); ty = s.find("meta", attrs={"property": "og:type"})
        if h1 and (re.search(r"(?i)/products?/[^/]+", url) or (ty and "product" in str(ty.get("content")).lower())):
            body = s.find("main") or s.body or s; c = a = ""
            if cur and amt and re.fullmatch(r"\d+(\.\d+)?", str(amt.get("content")).strip()) and re.fullmatch(r"[A-Z]{3}", str(cur.get("content")).strip()): a, c = amt["content"].strip(), cur["content"].strip()
            else:
                got = {(CUR[m.group(1).lower().rstrip(".")], re.sub(r"[,\s]", "", m.group(2))) for m in PRICE.finditer(clean(body.get_text(" ")))}
                if len(got) == 1: c, a = got.pop()                             # several prices on the page: not clear which one belongs to the product
            if a and re.sub(r"\.0+$", "", a) in re.sub(r"[,\s]", "", clean(body.get_text(" "))):
                out.append({"@type": "Product", "name": h1, **({"image": img} if img else {}), "offers": {"@type": "Offer", "price": a, "priceCurrency": c, "url": url}}); kinds.append("product (name and price)")
        bc = crumbs(s, url, env.base, h1)
        if len(bc) >= 2: out.append({"@type": "BreadcrumbList", "itemListElement": [{"@type": "ListItem", "position": i, "name": n, "item": u} for i, (n, u) in enumerate(bc, 1)]}); kinds.append("where the page sits in the site")
    fq = faq_pairs(s)
    if fq: out.append({"@type": "FAQPage", "mainEntity": [{"@type": "Question", "name": q, "acceptedAnswer": {"@type": "Answer", "text": a}} for q, a in fq]}); kinds.append(f"{len(fq)} questions and answers")
    if not out: return None, []
    return ({"@context": "https://schema.org", **out[0]} if len(out) == 1 else {"@context": "https://schema.org", "@graph": out}), kinds


# ---------------------------------------------------------------- links
A_TAG = re.compile(r"<a\b(?:\"[^\"]*\"|'[^']*'|[^'\">])*>", re.I)
HREF = re.compile(r"(\shref\s*=\s*)(\"[^\"]*\"|'[^']*')", re.I)
HIDE = re.compile(r"(<script\b.*?</script\s*>|<style\b.*?</style\s*>|<!--.*?-->|<\?.*?(?:\?>|\Z))", re.S | re.I)
def href_of(tag): m = HREF.search(tag); return html.unescape(m.group(2)[1:-1]).strip() if m else ""
def links_to(h, page, url):
    """The <a> tags of the page that go to this address."""
    return [t for i, p in enumerate(HIDE.split(h)) if i % 2 == 0 for t in A_TAG.findall(p) if href_of(t) and same(urljoin(page, href_of(t)), url)]
def only_in_menu(h, page, url):
    from .static import _tree, _ups, _attr
    ls = [e for e in _tree(h) if e["tag"] == "a" and same(urljoin(page, html.unescape(_attr("<a " + e["attrs"] + ">", "href") or "#")), url)]
    return bool(ls) and all({"nav", "header", "footer"} & {x["tag"] for x in _ups(e)} for e in ls)

def link_changes(code, issue, ctx, env):
    out = []
    for old in dict.fromkeys(re.findall(r"links to (\S+) which (?:returns|goes on to)", str(issue.get("detail") or ""))):
        if bare(urlparse(old).netloc) != ctx["host"] or not links_to(ctx["html"], ctx["url"], old): continue
        if not env.static and only_in_menu(ctx["html"], ctx["url"], old): continue              # a WordPress menu is changed once, in WordPress
        st, final, hops = env.status(old)
        if st == 200 and hops and bare(urlparse(final).netloc) == ctx["host"] and not is_home(final): out.append({"from": old, "to": final, "why": "moved"})
        elif st in (404, 410):
            m = best_match(old, env.urls)
            if m and env.status(m)[0] == 200 and not env.status(m)[2] and not same(m, ctx["url"]): out.append({"from": old, "to": m, "why": "match"})
            else: out.append({"from": old, "to": None, "why": "gone"})
    return out[:15]

def new_link(url, orphan, env):
    """(page, words) where the words of the orphan's name already stand in normal text and can become a link to it."""
    from .static import add_link
    name = re.split(r"\s+[|–—-]\s+|:\s", orphan["h1"] or orphan["title"])[0]; toks = re.findall(r"[^\W_][\w'’-]*", name); core = words(name) & (words(orphan["title"]) | words(path_of(url)))
    if len(core) < 2: return None
    phrases = sorted({" ".join(toks[i:j]) for i in range(len(toks)) for j in range(i + 2, len(toks) + 1) if toks[i].lower() not in STOP and toks[j - 1].lower() not in STOP
                      and len(words(" ".join(toks[i:j])) & core) >= max(2, round(.6 * len(core)))}, key=lambda p: -len(p))
    for src in sorted([u for u in env.urls if not like(u, url)], key=lambda u: -len(words(path_of(u)) & core)):
        h = env.page(src)
        if not h or links_to(h, src, url) or re.search(r"(?i)<meta[^>]+noindex", h): continue
        for p in phrases:
            if len(p) < 8 or len(p) > 80: continue
            try: new = add_link(h, 1, p, url, urlparse(src).netloc.lower())
            except RuntimeError: continue
            return src, clean(re.search(r'<a [^>]*data-sab="1">(.*?)</a>', new, re.S).group(1))
    return None


# ---------------------------------------------------------------- one fix for one problem
def generate(issue, ctx, site, env):
    """(fix | None, [notes]). ctx is None for addresses that do not load themselves (404s and redirects)."""
    code, url = issue["code"], issue["url"]; no = lambda why: (None, [why]); num = f"tech_issues #{issue.get('id')} {code}"
    def F(ft, before, after, data, why, c, target=None, **kw): return {"fix_type": ft, "target_url": target or url, "before": before, "after": after, "data": data, "rationale": why, "confidence": c, "evidence": f"{num}; live page fetched {target or url}", "source": "rule", **kw}, []
    if code == "social_missing":
        t = social_data(ctx, env)
        if not t: return no("nothing on the page to fill the social tags with")
        N = {"og:title": "Title", "og:description": "Text", "og:image": "Picture", "og:url": "Address", "og:type": "Kind of page", "twitter:card": "Preview size"}
        return F("social_tags", "Not set: " + ", ".join(N[x[1]].lower() for x in t), "\n".join(f"{N[x[1]]}: {x[2]}" for x in t), {"tags": t}, "When somebody shares this page on WhatsApp, Facebook or LinkedIn, the preview shows the page's own title, text and picture.", "High")
    if code == "schema_missing":
        d, kinds = schema_data(ctx, env)
        return F("schema_add", "No information for search engines on this page", json.dumps(d, ensure_ascii=False, indent=1), {"json_ld": d}, "Tells Google in its own format what is already written on the page: " + ", ".join(kinds) + ". Visitors see no change.", "High") if d else no("no facts on the page for structured data")
    if code in ("h1_missing", "h1_multiple", "heading_skip"):
        ch = heading_changes(code, ctx["html"], ctx["title"])
        if not ch or len(ch) > 15: return no("no clear heading change")
        L = lambda lv, x: ("No heading" if lv == "div" else lv.upper()) + ": " + (x["shown"][:120] or "(logo or picture)")
        why = {"h1_missing": "The page has no main heading. Its first heading already names the topic, so it becomes the main heading (H1).", "h1_multiple": "The page has more than one main heading (H1). The one that fits the page title stays, the others become normal headings.",
               "heading_skip": "Heading levels are skipped, which makes the page harder to follow for screen readers and search engines."}[code]
        return F("headings_fix", "\n".join(L(f"h{x['level']}", x) for x, _ in ch), "\n".join(L(n, x) for x, n in ch), {"changes": [{"text": x["text"], "from": f"h{x['level']}", "to": n, "nth": x["nth"], "left": sum(1 for y in headings(ctx["html"]) if (y["level"], y["text"]) == (x["level"], x["text"])) - sum(1 for y, _ in ch if (y["level"], y["text"]) == (x["level"], x["text"]))} for x, n in ch]},
                 why + " The words stay the same, but the size of the text can change: look at the page afterwards.", "Medium")
    if code in ("broken_link", "link_redirects"):
        ch = link_changes(code, issue, ctx, env)
        if not ch: return no("the link is not in the text of the page any more, or it sits in the menu")
        A = {"moved": "{} (where it leads today)", "match": "{} (the page that fits its name)"}
        return F("link_fix", "\n".join(x["from"] for x in ch), "\n".join(A[x["why"]].format(x["to"]) if x["to"] else "Link removed, the words stay" for x in ch), {"page": ctx["url"], "links": [{"from": x["from"], "to": x["to"]} for x in ch]},
                 "These links on the page lead to an address that does not exist." if code == "broken_link" else "These links take a detour over an old address. They now go straight to the right page.", "High" if all(x["why"] == "moved" for x in ch) else "Medium")
    if code == "orphan":
        got = new_link(url, ctx, env)
        if not got: return no("no other page mentions this topic in its text")
        return F("link_add", f"No other page links to {url}", f"On {got[0]} the words “{got[1]}” become a link to {url}", {"anchor": got[1], "url": url}, "Visitors and Google can hardly find a page that no other page links to.", "Medium", target=got[0], issue_url=url)
    if code in UPGRADE:
        p = path_of(url); st, final, hops = env.status(url)
        if is_home(url) or urlparse(url).query or not SAFE_PATH.fullmatch(p) or path_of(env.base).strip("/") or urlparse(url).netloc.lower() != urlparse(env.base).netloc.lower(): return no("this address needs a change by hand")
        if code == "status_4xx":
            to = best_match(url, env.urls) if st in (404, 410) else None
            if not to or env.status(to)[0] != 200 or env.status(to)[2]: return no("no page clearly fits this missing address")
            why, c = "The address does not exist any more, but this page clearly fits its name. Visitors and Google are sent there.", "Medium"
        else:
            to = final
            if st != 200 or not hops or is_home(to) or urlparse(to).query or bare(urlparse(to).netloc) != bare(urlparse(env.base).netloc) or like(to, url): return no("the target of this redirect needs a decision by hand")
            why, c = ("The address takes several hops. It now goes to its final page in one step.", "High") if hops > 1 else ("The address is marked as moved for a short time only. If the move is final, Google should be told so.", "Medium")
        return F("redirect_add", f"{url} ({'page not found' if code == 'status_4xx' else 'goes over ' + str(hops) + (' steps' if hops > 1 else ' temporary step')})", f"{url} goes to {to} (permanent, 301)", {"from": p, "to": to, "only_404": code == "status_4xx"}, why, c)
    if code == "utility_page":
        if env.important(url): return no("the home page links to this page, so it stays visible")
        c = env.clicks(url)
        if c is None: return no("no Google numbers for this website: a page is only hidden when we know that nobody finds it")
        if c > 0: return no("people find this page through Google")
        return F("noindex_add", "Google may show this page", "Google is asked not to show this page. Visitors with the address can still open it.", {}, "This page has no content for searchers (a test, thank-you or archive page) and got no clicks from Google in 90 days.", "Medium")
    if code == "duplicate_page":
        m = re.search(r"same text as (\S+)", str(issue.get("detail") or "")); to = m.group(1) if m else ""
        if not to or env.important(url) or env.status(to)[0] != 200 or env.status(to)[2] or bare(urlparse(to).netloc) != ctx["host"]: return no("which of the two pages should stay needs a decision by hand")
        a, b = env.clicks(url), env.clicks(to)
        if a is not None and a > (b or 0): return no("this copy gets more visitors than the other page: decide by hand which one stays")
        ctx["canon_target"] = to
        return F("canonical_set", ctx["canonicals"][0] if ctx["canonicals"] else "", f'<link rel="canonical" href="{html.escape(to, quote=True)}">', None, f"This page has the same text as {to}. Google is told that the other page is the original. Both pages stay online.", "Medium" if a is not None else "Low")
    return no("no rule for " + code)


def validate(fix, ctx, site, env):
    """List of problems; empty = acceptable. A second look at the finished fix, independent of how it was made."""
    ft, d, e = fix["fix_type"], fix.get("data") or {}, []; host = bare(urlparse(fix["target_url"]).netloc); own = lambda u: re.match(r"https?://[^\s\"'<>]+$", u or "") and bare(urlparse(u).netloc) == host
    if ft == "social_tags":
        ok = {ctx["title"], ctx["meta"], "article", "website", "summary", "summary_large_image"}
        for a, n, v in d["tags"]:
            if n not in OG + TW: e.append("unknown tag " + n)
            elif n == "og:url" and not (own(v) and same(v, ctx["url"])): e.append("og:url is not this page")
            elif n == "og:image" and not re.match(r"https?://[^\s\"'<>]+$", v): e.append("bad picture address")
            elif n not in ("og:url", "og:image") and v not in ok: e.append(n + " is not from the page")
    elif ft == "schema_add":
        from .static import _bad_schema
        j = d["json_ld"]; n = site.get("nap") if isinstance(site.get("nap"), dict) else {}; known = visible_text(ctx["html"]) + " " + low(ctx["title"] + " " + ctx["h1"]) + " home " + low(" ".join(str(v) for v in n.values()))
        if _bad_schema(j): e.append("Review / Rating data is not allowed")
        def walk(o, k=""):
            if isinstance(o, dict): [walk(v, x) for x, v in o.items()]
            elif isinstance(o, list): [walk(v, k) for v in o]
            elif isinstance(o, str) and k in ("name", "headline", "text", "address", "telephone") and low(o) not in known: e.append("not on the page: " + o[:40])
        walk(j)
    elif ft == "headings_fix":
        if not d["changes"] or any(not re.fullmatch(r"h[1-6]", c["from"]) or not re.fullmatch(r"h[1-6]|div", c["to"]) or c["from"] == c["to"] for c in d["changes"]): e.append("bad heading change")
    elif ft == "link_fix":
        if any(not own(x["from"]) or (x["to"] is not None and not own(x["to"])) for x in d["links"]): e.append("links must stay on this website")
    elif ft == "link_add":
        if not own(d["url"]) or not 2 <= len(d["anchor"]) <= 80: e.append("links must stay on this website")
    elif ft == "redirect_add":
        if not SAFE_PATH.fullmatch(d["from"]) or d["from"].strip("/") == "" or not own(d["to"]) or path_of(d["to"]).rstrip("/") == d["from"].rstrip("/"): e.append("bad redirect")
    elif ft == "noindex_add":
        if is_home(fix["target_url"]) or env.important(fix["target_url"]) or env.clicks(fix["target_url"]) != 0: e.append("this page must stay visible")
    return e


# ---------------------------------------------------------------- the exact edit of an HTML file, and the check of the live page
def _need(c, m):
    if not c: raise RuntimeError(m)
def _head(text, add):
    _need("</head>" in text.lower(), "no </head> in this file"); i = text.lower().rindex("</head>"); return text[:i] + add + text[i:], [{"old": "", "new": add}]
def meta_tag(attr, name, v): return f'<meta {attr}="{name}" content="{html.escape(v, quote=True)}">'
NOINDEX = '<meta name="robots" content="noindex,follow" data-sab="noindex">'

def edit(ft, text, fix):
    """(new_text, pairs for the undo). Raises RuntimeError with a plain message when the file does not look as expected."""
    d = fix.get("data") or {}
    if ft == "social_tags":
        miss = [t for t in d["tags"] if not has_meta(text, t[1])]; _need(miss, "the social tags are already in this file"); return _head(text, "".join(meta_tag(*t) + "\n" for t in miss))
    if ft == "noindex_add":
        _need(not re.search(r"(?i)<meta\b[^>]*name=[\"']robots[\"'][^>]*noindex", text), "this page is already hidden from Google"); return _head(text, NOINDEX + "\n")
    if ft == "headings_fix":
        hs = {(f"h{x['level']}", x["text"], x["nth"]): x for x in headings(text)}; todo = []
        for c in d["changes"]:
            x = hs.get((c["from"], c["text"], c["nth"])); _need(x, f"the heading “{c['text'][:60]}” was not found in this file"); todo.append((x, c["to"]))
        pairs = []
        for x, to in sorted(todo, key=lambda t: -t[0]["start"]):
            old = text[x["start"]:x["end"]]; new = re.sub(r"(?i)</h[1-6](\s*>\s*)$", lambda m: f"</{to}{m.group(1)}", re.sub(r"(?i)^<h[1-6]", f'<{to} data-sab-was="h{x["level"]}"', old, count=1), count=1)
            text = text[:x["start"]] + new + text[x["end"]:]; pairs.append({"old": old, "new": new})
        return text, pairs
    if ft == "link_fix":
        parts, pairs = HIDE.split(text), []
        for l in d["links"]:
            hit = 0
            for i in range(0, len(parts), 2):
                for tag in dict.fromkeys(t for t in A_TAG.findall(parts[i]) if href_of(t) and same(urljoin(d["page"], href_of(t)), l["from"])):
                    if l["to"] is None:
                        def cut(m):
                            new = f'<span data-sab="unlinked">{m.group(1)}</span>'; pairs.append({"old": m.group(0), "new": new}); return new
                        parts[i], n = re.subn(re.escape(tag) + r"((?:(?!<a\b).)*?)</a\s*>", cut, parts[i], flags=re.S | re.I)
                    else:
                        frag = urlparse(href_of(tag)).fragment; new = HREF.sub(lambda m: ' data-sab="link"' + m.group(1) + '"' + html.escape(l["to"] + ("#" + frag if frag else ""), quote=True) + '"', tag, count=1)
                        n = parts[i].count(tag); parts[i] = parts[i].replace(tag, new); pairs.append({"old": tag, "new": new})
                    hit += n
            _need(hit, f"the link to {l['from']} was not found in this file (it may come from a menu that is added by the server)")
        return "".join(parts), pairs
    raise RuntimeError("no automatic edit for fix type " + str(ft))

def has_meta(h, name): return any((m.get("content") or "").strip() for m in soup_of(h).find_all("meta") if (m.get("property") or m.get("name") or "").lower() == name)
def verify(ft, fix, text, page):
    d = fix.get("data") or {}
    if ft == "social_tags":
        got = {((m.get("property") or m.get("name") or "").lower(), low(m.get("content"))) for m in soup_of(text).find_all("meta")}; return all((n, low(v)) in got for _, n, v in d["tags"])
    if ft == "noindex_add": return bool(re.search(r"(?i)<meta\b(?=[^>]*\bname=[\"']robots[\"'])[^>]*noindex", text))
    if ft == "schema_add":
        for m in re.finditer(r"(?is)<script\b[^>]*application/ld\+json[^>]*>(.*?)</script>", text):
            try:
                if json.loads(m.group(1)) == d["json_ld"]: return True
            except ValueError: pass
        return False
    if ft == "headings_fix":
        hs = headings(text); n = lambda t, x: sum(1 for h in hs if f"h{h['level']}" == t and h["text"] == x)
        moved = {(c["to"], c["text"]) for c in d["changes"]}          # the same words one level down can have taken the place of a changed heading
        return all((c["to"] == "div" or n(c["to"], c["text"]) >= 1) and ((c["from"], c["text"]) in moved or n(c["from"], c["text"]) <= c["left"]) for c in d["changes"])
    if ft == "link_fix": return all(not links_to(text, page, l["from"]) and (l["to"] is None or links_to(text, page, l["to"])) for l in d["links"])
    if ft == "link_add": return bool(links_to(text, page, d["url"]))
    return False
def redirect_works(fix, page):
    """The old address answers 301 straight to the new page, and that page loads. No cache in between (?nc=)."""
    d = fix.get("data") or {}
    try: r = TA.http_get(page + "?nc=" + os.urandom(3).hex()); to = urljoin(page, r.headers.get("Location") or ""); return r.status_code in (301, 308) and same(to.split("?")[0], d["to"]) and TA.http_get(d["to"]).status_code == 200
    except Exception: return False
