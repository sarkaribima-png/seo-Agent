"""Quality gates for a drafted post. A failing gate sends the post to status 'needs_changes' with a plain-English reason; nothing here edits text.
Gates: word count | competitor names (site.competitor_names plus the competitor domains saved from uploads) | guarantee / ranking / cure claims and the site's banned terms |
medical disclaimer (medical sites) | links (internal ones must point at pages that exist, none to other sites) | title and meta length.
Used by content.write_one (when a draft is made) and by publisher (last look before going live). evaluate() is pure: pass the data in."""
import re, unicodedata
import html as _html
from urllib.parse import urlparse
from .humanize import plain, count_words, spaceless
from .extras import language

TITLE_MIN, TITLE_MAX, META_MIN, META_MAX = 30, 60, 110, 160
CLAIMS = re.compile(r"(?i)(?<![a-z])(guarantee[ds]?|100\s?%|risk[- ]free|zero risk|no risk|completely safe|totally safe|cure[sd]?|miracle|permanent(?:ly)? (?:results?|fix|solution|removal)|"
                    r"scar[- ]?less|painless|no pain|best (?:doctor|surgeon|clinic|hospital)|number one|#\s?1|top[- ](?:rated|ranked)|rank(?:s|ed|ing)? (?:#?1|first|top)|"
                    r"top 1|guaranteed? (?:results?|ranking))(?![a-z])")
VARY = re.compile(r"(?is)(results?|risks?|outcomes?|recovery)[^.]{0,90}\b(differ|differs|vary|varies|varying|depend|depends|different)\b|\b(differ|vary|varies)\b[^.]{0,60}\b(person|patient|individual|body|bodies)\b")
ADVICE = re.compile(r"(?is)\b(talk|speak|consult|see|ask|meet|visit|check with|discuss)\b[^.]{0,70}\b(doctor|surgeon|specialist|physician|health ?care|clinician|qualified)\b|\b(doctor|surgeon|specialist|physician)\b[^.]{0,50}\b(must|needs? to|should|can)\b[^.]{0,30}\b(assess|examine|check|advise|decide|evaluate)")
# "Medically reviewed by Dr. X" may only be printed by the page builder, and only after a doctor confirmed it. The article text itself never says it.
REVIEW_CLAIM = re.compile(r"(?i)\b(?:medically|clinically|doctor)[- ](?:reviewed|verified|approved|checked)\b|\b(?:article|post|page|blog|guide|content|information)\b[^.]{0,20}\b(?:was|is|has been|were)\s+(?:\w+\s+)?(?:reviewed|checked|verified|approved)\s+by\b|\breviewed by:?\s+(?:dr\b|doctor\b)")
DANGLING = {"and", "or", "of", "the", "a", "an", "to", "for", "with", "in", "on", "at", "by", "from", "as", "but", "nor", "so", "than", "that", "which", "who", "how", "what", "when", "where", "why", "if", "is", "are",
            "was", "be", "can", "may", "will", "your", "our", "their", "its", "his", "her", "my", "this", "these", "about", "after", "before", "into", "first", "more", "most", "some", "any", "every", "each", "both", "not", "vs", "&", "+", "-", "|", "/"}
GENERIC = {"clinic", "hospital", "doctor", "surgery", "health", "care", "medical", "center", "centre", "plastic", "cosmetic", "surgeon", "institute"}


def _bare(h): return re.sub(r"^www\.", "", (h or "").strip().lower())
def host_of(u):
    u = (u or "").strip()
    return _bare(urlparse(u if "//" in u else "//" + u).netloc.split("@")[-1].split(":")[0])
def norm_path(u):
    p = urlparse(u or "").path or "/"; return re.sub(r"/index\.(html?|php)$", "/", p).rstrip("/").lower() or "/"

def competitor_terms(domains=(), names=(), own_domain=""):
    """Words that must not appear: names the site lists, plus the brand part of each competitor domain ('www.acme-clinic.com' -> 'acme-clinic', 'acme clinic', 'acmeclinic') and the domain itself."""
    out = {n.strip().lower() for n in names if n and len(n.strip()) >= 3}; own = _bare(own_domain)
    for d in domains:
        h = host_of(d) if d else ""
        if not h or h == own: continue
        out.add(h); stem = h.split(".")[0]
        if len(stem) >= 4 and stem not in GENERIC and stem != own.split(".")[0]: out |= {stem, stem.replace("-", " "), stem.replace("-", "")}
    return {t for t in out if t}

def _find(term, text): return re.search(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])", text) is not None

def width(s):
    """Length as Google shows it: a Chinese or Japanese character takes the room of two letters, a vowel sign on top of a letter takes none. Plain English: len(s)."""
    s = s or ""
    return len(s) if s.isascii() else sum(0 if unicodedata.category(c) == "Mn" else 2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)
def _head(s, w):
    """The longest beginning of s that is not wider than w."""
    n = 0
    for i, c in enumerate(s):
        n += width(c)
        if n > w: return s[:i]
    return s

def fit_text(s, lo, hi):
    """Make a title or description fit `hi` characters by cutting whole words (never mid-word), and leave no dangling 'and', 'of', ':' at the end.
    A description is cut at the end of a sentence when that still leaves at least `lo` characters. Text that cannot be cut (one long word) comes back unchanged."""
    s = re.sub(r"\s+", " ", _html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip().strip("\"\u201c\u201d").strip()
    if width(s) <= hi: return re.sub(r"[\s:;,|&/\u2013\u2014-]+$", "", s)
    ends = [m.end() for m in re.finditer(r"[.!?](?=\s)|[\u0964\u3002\uff01\uff1f]", s) if lo <= width(s[:m.end()]) <= hi]
    if ends: return s[:ends[-1]]
    head = _head(s, hi + 1)
    if spaceless(s):      # no spaces to cut at: stop at a comma, else at the limit
        cut = _head(s, hi); m = [x.start() for x in re.finditer(r"[\uff0c\u3001\uff1a\uff1b|\s]", cut) if width(cut[:x.start()]) >= lo]; return cut[:m[-1]] if m else cut
    if " " not in head: return s
    words = head[:head.rindex(" ")].split(" ")
    while words:
        last = re.sub(r"[\s:;,|/\u2013\u2014-]+$", "", words[-1])
        if not last or last.lower() in DANGLING: words.pop(); continue
        words[-1] = last
        text = " ".join(words)
        if text.count("(") > text.count(")"): words = text[:text.rindex("(")].split(); continue      # do not stop inside a bracket
        return text
    return s

def claim_problems(site, text):
    """Claim and banned words in a short text (title, description)."""
    low = (text or "").lower()
    return sorted({m.group(0).lower() for m in CLAIMS.finditer(low)} | {b for b in (site.get("banned_terms") or []) if b and _find(b.lower(), low)})
def title_ok(site, s): return TITLE_MIN <= width(s) <= TITLE_MAX and not claim_problems(site, s)
def meta_ok(site, s): return META_MIN <= width(s) <= META_MAX and not claim_problems(site, s)

def links_of(html): return re.findall(r'<a\b[^>]*\bhref=["\']([^"\']+)', html or "", re.I)

def evaluate(site, post, known_urls=(), competitor_domains=(), own_hosts=()):
    """-> {"ok": bool, "reasons": [plain English], "gates": {name: {"ok", "detail"}}}.  post: title, html, meta_title, meta_description, target_words.
    known_urls: URLs (or paths) of pages that exist on the site; own_hosts: extra host names that count as this site (domain is always included)."""
    medical = site.get("profile") == "medical" or bool(site.get("reviewer_required")); html = post.get("html") or ""; text = plain(html)
    g = {}
    def gate(name, ok, detail): g[name] = {"ok": bool(ok), "detail": "" if ok else detail}
    # 1 words
    words = count_words(text); tgt = post.get("target_words")
    lo, hi = (int(tgt * 0.85), int(tgt * 1.2)) if tgt else (int(site.get("min_post_words") or 500), 10 ** 6)
    gate("word_count", lo <= words <= hi, f"The article has {words} words; it should have {lo} to {hi}." if tgt else f"The article has {words} words; it should have at least {lo}.")
    # 2 competitors
    low = " ".join([post.get("title") or "", post.get("meta_title") or "", post.get("meta_description") or "", text, " ".join(links_of(html))]).lower()
    hit = sorted(t for t in competitor_terms(competitor_domains, site.get("competitor_names") or [], site.get("domain") or "") if _find(t, low))
    gate("competitors", not hit, "The article mentions another clinic or website (" + ", ".join(hit[:3]) + "). Remove it.")
    # 3 claims
    cl = sorted({m.group(0).lower() for m in CLAIMS.finditer(low)}); banned = sorted(b for b in (site.get("banned_terms") or []) if b and _find(b.lower(), low))
    gate("claims", not (cl or banned), "The article makes a promise or claim that is not allowed (" + ", ".join((cl + banned)[:3]) + "). Reword it.")
    if REVIEW_CLAIM.search(low) and g["claims"]["ok"]: gate("claims", False, "The text says that a doctor has reviewed it. Only the page itself may show that, after a doctor has confirmed it. Remove that sentence.")
    # 4 disclaimer
    if medical and not language(post):      # other languages: extras.foreign_problems asks the model
        miss = [m for m, rx in (("that results and risks differ from person to person", VARY), ("that a qualified doctor needs to assess each person", ADVICE)) if not rx.search(text)]
        gate("disclaimer", not miss, "The article does not say " + " or ".join(miss) + ". Add one calm sentence.")
    else: gate("disclaimer", True, "")
    # 5 links
    hosts = {_bare(site.get("domain") or "")} | {_bare(h) for h in own_hosts if h} | {h for h in (_bare(x) for x in (site.get("host_aliases") or "").replace(",", " ").split()) if h}
    known = {norm_path(u) for u in known_urls if u}; ext, missing, internal = [], [], 0
    for href in links_of(html):
        if re.match(r"(?i)(mailto:|tel:|#|javascript:)", href): continue
        h = host_of(href) if re.match(r"(?i)(https?:)?//", href) else ""
        if h and h not in hosts: ext.append(href)
        else:
            internal += 1
            if known and norm_path(href) not in known: missing.append(href)
    need = int(site.get("min_internal_links") or 0)
    why = []
    if ext: why.append("It links to another website (" + ext[0][:60] + "). Links to other sites are not allowed.")
    if missing: why.append("It links to a page that does not exist on your site (" + missing[0][:60] + ").")
    if internal - len(missing) < need: why.append(f"It needs at least {need} link(s) to your own pages.")
    gate("links", not why, " ".join(why))
    # 6 title / meta
    mt, md = (post.get("meta_title") or "").strip(), (post.get("meta_description") or "").strip(); why = []
    if not TITLE_MIN <= width(mt) <= TITLE_MAX: why.append(f"The page title has {width(mt)} characters; it should have {TITLE_MIN} to {TITLE_MAX}.")
    if not META_MIN <= width(md) <= META_MAX: why.append(f"The short description has {width(md)} characters; it should have {META_MIN} to {META_MAX}.")
    gate("title_meta", not why, " ".join(why))
    reasons = [v["detail"] for v in g.values() if not v["ok"]]
    return {"ok": not reasons, "reasons": reasons, "gates": g}

def plain_gate(name, detail):
    """Plain-English sentence for a publisher gate result (the older gates keep technical details for the log)."""
    d = str(detail or "")
    m = re.match(r"grade ([\d.]+), max ([\d.]+)", d)
    if name == "readability" and m: return f"The writing is too hard to read (reading level {m.group(1)}; it should be {m.group(2)} or easier)."
    m = re.match(r"(\d+) words, allowed (\d+) to (\w+)", d)
    if name == "word_count" and m: return f"The article has {m.group(1)} words; it should have {m.group(2)} to {m.group(3)}."
    if name == "humanizer_lint": return "The writing sounds machine-made or breaks a writing rule: " + d + "."
    if name == "reviewer": return "Nobody has read and approved this post yet."
    if name == "approved": return "The post is not approved."
    if name == "content_present": return "The post has no title or no text."
    if name == "claims": return "The article makes a promise, ranking claim or names another clinic: " + d + "."
    return d if d.endswith((".", ")")) else d + "."

def needs_changes_note(res): return "Needs changes: " + " ".join(res["reasons"])[:900]


# ---------- data loaders (best effort; a missing table never blocks the gates) ----------
def load_competitor_domains(site_id, store=None):
    if store is None:
        from . import sb as store
    out = set()
    for t in ("competitor_pages", "competitor_keywords", "competitor_uploads"):
        try:
            for r in store.select(t, site_id=f"eq.{site_id}", select="competitor_domain", limit="2000"):
                if r.get("competitor_domain"): out.add(r["competitor_domain"])
        except Exception: pass
    return sorted(out)

def load_known_urls(site_id, store=None):
    """Pages that exist: published posts and audited pages."""
    if store is None:
        from . import sb as store
    out = set()
    for t, col, extra in (("content_posts", "publish_url", {"status": "eq.published"}), ("page_audits", "page", {})):
        try:
            for r in store.select(t, site_id=f"eq.{site_id}", select=col, limit="3000", **extra):
                if r.get(col): out.add(r[col])
        except Exception: pass
    return sorted(out)

def check_post(site, post, store=None, known_urls=None, competitor_domains=None):
    """evaluate() with the data read from the database."""
    sid = site.get("id")
    return evaluate(site, post, load_known_urls(sid, store) if known_urls is None else known_urls,
                    load_competitor_domains(sid, store) if competitor_domains is None else competitor_domains)
