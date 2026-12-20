"""Plan engine: turns competitor data + our own pages/Search Console data + the owner's settings into a ranked, dated content plan.
    python -m seo_agent.planner --site kalosa [--weeks 4] [--no-ai] [--preview]
    python -m seo_agent.planner --site kalosa --approve 12      # owner said yes: creates an approved content idea (the writer picks it up)
    python -m seo_agent.planner --site kalosa --skip 12 --reason "not relevant"
Rules (see CONTRACT): numbers come only from the database, missing data is written as DATA NOT AVAILABLE, never guessed.
No competitor names, ranking or guarantee words in titles or in the 'why' text. The reviewer gate is untouched: approving only creates an idea."""
import re, sys, json, math, argparse, datetime as dt
from collections import defaultdict
from urllib.parse import urlparse
from . import sb

NA = "DATA NOT AVAILABLE"
ACTIVE = ("approved", "drafting", "in_review", "scheduled", "published")      # plan items that already use a publishing slot / topic
SKIP_PATH = re.compile(r"/(category|tag|author|page|feed|wp-content|wp-json)(/|$)")
STOP = set("a an the in on of for to and or is are was be do does did how what why when which who can i my me you your with at by from as it its this that vs versus near me about".split())
# words that must never reach publishable text (titles / why): ranking, superiority and result-guarantee claims
CLAIM = re.compile(r"(?i)(\bbest\b|\btop\b|\bno\.? ?1\b|#\s?1\b|\bnumber one\b|\bleading\b|\bguarantee[sd]?\b|\b100\s?%|\bcheapest\b|\bpainless\b|\bscarless\b|\bfda\b|\bpermanent cure\b|\bcure[sd]?\b)")
MEDICAL = re.compile(r"(?i)medical|clinic|doctor|surg|derma|dental|health|hospital|plastic|gyne|cosmetic|hair transplant")
ACRONYMS = {"fue", "fut", "prp", "ivf", "mri", "ct", "uk", "usa", "gst", "seo", "pcos", "uti", "acl", "dhi", "gp"}
SMALL = {"a", "an", "the", "in", "on", "of", "for", "to", "and", "or", "vs", "at", "by", "with"}
W = {"volume": 30, "traffic": 15, "difficulty": 25, "competitors": 10, "own": 10, "intent": 10}   # score weights; renormalised over the parts that have data
INTENT_W = {"informational": 1.0, "commercial": 0.8, "comparison": 0.6, "transactional": 0.3}


# ---------- small database layer (tests replace `sb`) ----------
def _all(table, **params):
    out, off = [], 0
    while True:
        rows = sb.select(table, **params, limit="1000", offset=str(off))
        out += rows
        if len(rows) < 1000: return out
        off += 1000

def _try_all(table, gaps, **params):
    """Optional table: if it does not exist (or the read fails) say so instead of failing the whole plan."""
    try: return _all(table, **params)
    except Exception as e:
        # Only a table that is not there yet is a gap. A wrong column name or any other error must stop the plan:
        # carrying on without our own pages would plan topics we have already published.
        code = getattr(getattr(e, "response", None), "status_code", None)
        if code is not None and code != 404 and not re.search(r"(?i)relation \"?\w+\"? does not exist|could not find the table", str(e)): raise
        gaps.append(f"{table}: {NA} ({str(e)[:80]})"); return []

def _delete(table, match):
    if hasattr(sb, "delete"): return sb.delete(table, match)
    import requests
    r = requests.delete(sb._u(table), headers=sb._h(), params={k: f"eq.{v}" for k, v in match.items()}, timeout=30); r.raise_for_status()

def _now(): return dt.datetime.now(dt.timezone.utc).isoformat()


# ---------- text helpers ----------
def norm(text):
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (text or "").lower())).strip()

PRICE_WORDS = {"price", "pricing", "fee", "charge", "rate"}      # "cost" and "price" searches are one topic: two posts on them would compete
def tokens(text):
    out = set()
    for w in norm(text).split():
        if w in STOP: continue
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"): w = w[:-1]
        out.add("cost" if w in PRICE_WORDS else w)
    return frozenset(out)

def slug_text(url):
    p = urlparse(url or "").path.strip("/")
    return p.split("/")[-1].replace("-", " ").replace("_", " ") if p else ""

def conflict(a, b):
    """True when two topics would compete for the same search (cannibalization)."""
    if not a or not b: return False
    inter = len(a & b)
    if not inter: return False
    if inter / len(a | b) >= 0.6: return True
    small, big = (a, b) if len(a) <= len(b) else (b, a)
    return len(small) >= 3 and small <= big

def related(a, b):
    inter = len(a & b)
    return inter >= 2 and inter / len(a | b) >= 0.34

def title_case(kw):
    words, out = norm(kw).split(), []
    for i, w in enumerate(words):
        out.append(w.upper() if w in ACRONYMS else (w if (i and w in SMALL) else w.capitalize()))
    return " ".join(out)

def infer(keyword, hint=None):
    """(post_type, intent) from the wording of the search phrase. Deterministic."""
    k = norm(keyword)
    if re.search(r"\b(near me|book|appointment|buy|hire|order|booking)\b", k): return "faq", "transactional"
    if re.search(r"\b(vs|versus|difference between|compared?|alternative)\b", k): return "comparison", "comparison"
    if re.search(r"\b(cost|price|prices|pricing|fees|charges|affordable|budget)\b", k): return "cost", "commercial"
    if re.search(r"\b(how to|how do|steps|tips|ways to|prepare|preparation)\b", k): return "how-to", "informational"
    if re.search(r"\b(symptoms?|signs?|causes?|reasons?)\b", k): return "symptoms", "informational"
    if re.search(r"\b(recovery|healing|aftercare|after care|side effects?|results? timeline)\b", k): return "recovery", "informational"
    if re.search(r"\b(what is|meaning|definition|types? of|explained)\b", k): return "explainer", "informational"
    if re.search(r"\b(is it|can i|can you|does|do i|should i|safe|worth it|how long|how much|how many|when)\b", k): return "faq", "informational"
    intent = "commercial" if (hint or {}).get("commercial") and not (hint or {}).get("informational") else "informational"
    return "guide", intent

TEMPLATES = {"cost": "{k}: What Affects the Price and What to Ask", "comparison": "{k}: The Differences Explained", "how-to": "{k}: A Step-by-Step Guide",
             "symptoms": "{k}: Signs, Causes and Next Steps", "recovery": "{k}: What to Expect and How to Plan", "explainer": "{k}: A Plain-English Explanation",
             "faq": "{k}: Your Questions Answered", "guide": "{k}: A Practical Guide", "list": "{k}: What to Know"}

def make_title(keyword, post_type):
    k = title_case(keyword)
    t = TEMPLATES.get(post_type, TEMPLATES["guide"]).format(k=k)
    return t if len(t) <= 70 else (k if len(k) <= 70 else k[:70].rsplit(" ", 1)[0])

def unsafe_text(text, banned=(), names=()):
    """Reason string if the text holds a claim word, a banned term or a competitor name, else None."""
    t = text or ""; m = CLAIM.search(t)
    if m: return f"contains the claim word '{m.group(0)}'"
    low = t.lower(); sq = re.sub(r"[^a-z0-9]", "", low)
    for b in banned or []:
        if b and b.lower() in low: return f"contains the banned term '{b}'"
    for n in names:
        if (len(n) >= 5 and n in sq) or (n in set(norm(t).split())): return "contains a competitor name"
    return None

def competitor_names(domains, extra=()):
    names = set()
    for d in list(domains) + list(extra or []):
        host = (urlparse(d if "//" in d else "//" + d).netloc or d).lower().replace("www.", "")
        label = host.split(".")[0]
        for n in {re.sub(r"[^a-z0-9]", "", label), *[p for p in re.split(r"[^a-z0-9]+", label) if len(p) >= 5]}:
            if len(n) >= 4: names.add(n)
        names.add(re.sub(r"[^a-z0-9]", "", host))
    return {n for n in names if n}


# ---------- data loading ----------
def _num(x):
    try: return None if x is None or x == "" else float(x)
    except (TypeError, ValueError): return None

def load(site_id, gaps):
    site = (sb.select("sites", id=f"eq.{site_id}") or [None])[0]
    if not site: raise ValueError(f"unknown site: {site_id}")
    q = dict(site_id=f"eq.{site_id}")
    d = {"site": site,
         "settings": (_try_all("site_settings_owner", gaps, **q) or [{}])[0],
         "kw": _try_all("competitor_keywords", gaps, **q), "pages": _try_all("competitor_pages", gaps, **q),
         "posts": _try_all("content_posts", gaps, select="id,title,status,publish_url,slug,idea_id", **q) or [],
         "ideas": _try_all("content_ideas", gaps, select="id,title,primary_keyword,status", **q),
         "plan": _try_all("content_plan", gaps, **q),
         "gsc": _try_all("gsc_daily", gaps, select="page,impressions,clicks,position,date", **q),
         "gsc_q": []}
    try: d["gsc_q"] = _all("gsc_queries", **q)           # optional: query-level Search Console rows (query, impressions, clicks, position)
    except Exception: gaps.append("Search Console phrase-level data (gsc_queries): " + NA)
    return d

def medical(site): return bool(site.get("reviewer_required") or site.get("profile") == "medical" or MEDICAL.search(" ".join(str(site.get(k) or "") for k in ("niche", "profile"))))


def existing_topics(d):
    """Everything we already cover or decided about: [(label, tokens, url, kind)]."""
    out = []; idea_kw = {i.get("id"): i.get("primary_keyword") for i in d["ideas"]}
    for p in d["posts"]:
        if p.get("status") in ("rejected", "failed"): continue
        for txt in (p.get("primary_keyword") or idea_kw.get(p.get("idea_id")), p.get("title"), slug_text(p.get("publish_url")), (p.get("slug") or "").replace("-", " ")):
            if txt: out.append((p.get("title") or txt, tokens(txt), p.get("publish_url"), "page"))
    seen = {u for _, _, u, _ in out if u}
    for r in d["gsc"]:
        u = r.get("page")
        if u and u not in seen:
            seen.add(u); s = slug_text(u)
            if s: out.append((s, tokens(s), u, "page"))
    for i in d["ideas"]:
        for txt in (i.get("primary_keyword"), i.get("title")):
            if txt: out.append((i.get("title") or txt, tokens(txt), None, "idea"))
    for p in d["plan"]:
        if p.get("status") in ACTIVE + ("skipped", "changed") and p.get("primary_keyword"):
            out.append((p.get("title") or p["primary_keyword"], tokens(p["primary_keyword"]), None, "plan"))
    return [e for e in out if e[1]]

def own_pages(d):
    """url -> {impressions, position, clicks} over the data we hold (impression-weighted position)."""
    agg = defaultdict(lambda: [0.0, 0.0, 0.0])
    for r in d["gsc"]:
        i = _num(r.get("impressions")) or 0; a = agg[r.get("page")]
        a[0] += i; a[1] += (_num(r.get("position")) or 0) * i; a[2] += _num(r.get("clicks")) or 0
    return {u: {"impressions": int(a[0]), "position": round(a[1] / a[0], 1) if a[0] else None, "clicks": int(a[2])} for u, a in agg.items()}

def candidates(d, names, banned):
    """Group competitor rows into one candidate per search phrase. Returns (cands, skipped)."""
    page_traffic = {}
    for p in d["pages"]:
        if SKIP_PATH.search("/" + urlparse(p.get("url") or "").path.strip("/") + "/"): continue
        page_traffic[p.get("url")] = _num(p.get("traffic"))
    by = {}
    def get(k, hint=None):
        key = norm(k); c = by.setdefault(key, {"keyword": key, "volume": None, "difficulty": [], "position": None, "domains": set(), "urls": set(), "traffic": None, "hint": {}, "branded": False})
        return c
    for r in d["kw"]:
        if not norm(r.get("keyword")): continue
        c = get(r["keyword"]); v = _num(r.get("volume")); dff = _num(r.get("difficulty") if r.get("difficulty") is not None else r.get("kd")); pos = _num(r.get("position"))
        if v is not None: c["volume"] = max(c["volume"] or 0, v)
        if dff is not None: c["difficulty"].append(dff)
        if pos is not None: c["position"] = pos if c["position"] is None else min(c["position"], pos)
        dom = r.get("competitor_domain") or r.get("competitor")
        if dom: c["domains"].add(dom)
        if r.get("url"): c["urls"].add(r["url"])
        c["branded"] = c["branded"] or bool(r.get("branded"))
        for f in ("informational", "commercial"): c["hint"][f] = c["hint"].get(f) or bool(r.get(f))
    for p in d["pages"]:
        if SKIP_PATH.search("/" + urlparse(p.get("url") or "").path.strip("/") + "/") or not norm(p.get("top_keyword")): continue
        c = get(p["top_keyword"]); dom = p.get("competitor_domain") or p.get("competitor")
        if dom: c["domains"].add(dom)
        if p.get("url"): c["urls"].add(p["url"])
        tv = _num(p.get("top_kw_volume"))
        if tv is not None: c["volume"] = max(c["volume"] or 0, tv)
    out, skipped = [], []
    for c in by.values():
        ts = [page_traffic[u] for u in c["urls"] if page_traffic.get(u) is not None]
        c["traffic"] = max(ts) if ts else None
        c["difficulty"] = round(sum(c["difficulty"]) / len(c["difficulty"]), 1) if c["difficulty"] else None
        k = c["keyword"]
        if len(k.split()) < 2 and len(k) < 8: skipped.append((k, "too short to be a clear topic")); continue
        if c["branded"]: skipped.append((k, "a brand search, not a topic")); continue
        why = unsafe_text(k, banned, names)
        if why: skipped.append((k, why)); continue
        out.append(c)
    return out, skipped


# ---------- scoring ----------
def _log(v, top): return min(1.0, math.log10(1 + max(v, 0)) / top)

def score_one(c, own, intent):
    parts, have = {}, {}
    if c["volume"] is not None: parts["volume"] = _log(c["volume"], 4)
    if c["traffic"] is not None: parts["traffic"] = _log(c["traffic"], 4)
    if c["difficulty"] is not None: parts["difficulty"] = max(0.0, 1 - c["difficulty"] / 100)
    if c["domains"]: parts["competitors"] = min(1.0, len(c["domains"]) / 3)
    if own and own.get("impressions"):
        pos = own.get("position"); fit = 0.5 if pos is None else (1.0 if 8 <= pos <= 30 else 0.5 if pos > 30 else 0.3)
        parts["own"] = 0.7 * _log(own["impressions"], 3.5) + 0.3 * fit
    parts["intent"] = INTENT_W.get(intent, 0.5)
    tot = sum(W[k] for k in parts)
    return round(100 * sum(W[k] * v for k, v in parts.items()) / tot, 1), sorted(parts)

def confidence(c, own):
    have_v, have_d = c["volume"] is not None, c["difficulty"] is not None
    have_t = c["traffic"] is not None; strong = have_t or bool(own and own.get("impressions")) or len(c["domains"]) >= 2
    if have_v and have_d and strong: return "High"
    if (have_v or have_t) and sum([have_v, have_d, have_t, strong]) >= 2: return "Medium"
    return "Low"

def evidence(c, own, rel_page, rel_stats):
    f = lambda v, fmt="{:,.0f}": NA if v is None else fmt.format(v)
    ev = [{"label": "Monthly searches", "value": f(c["volume"]), "source": "competitor keyword data"},
          {"label": "Difficulty (0-100, lower is easier)", "value": f(c["difficulty"], "{:.0f}"), "source": "competitor keyword data"},
          {"label": "Visits to the most-visited competing page per month", "value": f(c["traffic"]), "source": "competitor page data"},
          {"label": "Competing sites ranking for it", "value": str(len(c["domains"])) if c["domains"] else NA, "source": "competitor data"},
          {"label": "Best competing position", "value": f(c["position"], "{:.0f}"), "source": "competitor keyword data"}]
    if own and own.get("impressions"):
        ev.append({"label": "Our impressions for this phrase", "value": f"{own['impressions']:,}", "source": "Search Console"})
        ev.append({"label": "Our average position for this phrase", "value": f(own.get("position"), "{:.1f}"), "source": "Search Console"})
    else: ev.append({"label": "Our impressions for this phrase", "value": NA, "source": "Search Console"})
    if rel_page:
        ev.append({"label": "Related page we already have", "value": rel_page, "source": "our site"})
        if rel_stats and rel_stats.get("impressions"):
            ev.append({"label": "Impressions of that page", "value": f"{rel_stats['impressions']:,}", "source": "Search Console"})
            ev.append({"label": "Average position of that page", "value": f(rel_stats.get("position"), "{:.1f}"), "source": "Search Console"})
    return ev


# ---------- the 'why' text ----------
def facts_for(item):
    return {ev["label"]: ev["value"] for ev in item["evidence"]} | {"topic gap": "we have no page on this topic yet", "content type": item["post_type"], "search intent": item["intent"]}

def template_why(item):
    e = {x["label"]: x["value"] for x in item["evidence"]}; real = lambda k: e.get(k) not in (None, NA)
    s = ["We have no page on this topic yet."]
    if real("Monthly searches"): s.append(f"About {e['Monthly searches']} people search for it each month.")
    if real("Visits to the most-visited competing page per month"): s.append(f"The most-visited competing page gets an estimated {e['Visits to the most-visited competing page per month']} visits a month.")
    if real("Competing sites ranking for it"): s.append(f"{e['Competing sites ranking for it']} competing site(s) rank for it.")
    if real("Difficulty (0-100, lower is easier)"): s.append(f"Difficulty is {e['Difficulty (0-100, lower is easier)']} out of 100 (lower is easier).")
    if real("Our impressions for this phrase"):
        s.append(f"Our site already appears for it {e['Our impressions for this phrase']} times" + (f" at an average position of {e['Our average position for this phrase']}." if real("Our average position for this phrase") else "."))
    if real("Related page we already have"):
        s.append(f"A related page of ours ({e['Related page we already have']}) will be linked to rather than repeated." )
    missing = [k for k in ("Monthly searches", "Difficulty (0-100, lower is easier)") if not real(k)]
    if missing: s.append("Not available: " + ", ".join(m.split(" (")[0].lower() for m in missing) + f" ({NA}).")
    return " ".join(s)

WHY_SYS = ("You write one short 'why this topic' note for a clinic or business owner who is not technical. Use plain English, at most 3 sentences. "
           "Use ONLY the facts in the JSON; never add a number, price, ranking, result or claim that is not in it. Say 'DATA NOT AVAILABLE' for a missing fact if you mention it. "
           "Never name a competitor or a website. Never use the words best, top, number one, guarantee, cure, painless. Reply with the text only.")

def _numbers(s): return {n.replace(",", "").rstrip(".") for n in re.findall(r"\d[\d,]*\.?\d*", s or "")}

def why_ok(text, facts, banned, names):
    if not text or len(text) > 500 or unsafe_text(text, banned, names): return False
    allowed = _numbers(json.dumps(facts)) | {"0", "1", "2", "3", "100"}
    return _numbers(text) <= allowed and not re.search(r"https?://|www\.|\.com|\.in\b", text)

def why_text(item, site_id, banned, names, use_llm=True):
    base = template_why(item)
    if use_llm:
        try:
            from . import llm
            facts = facts_for(item)
            t = (llm.ask(WHY_SYS, json.dumps({"topic": item["title"], "facts": facts}), agent="planner", site_id=site_id, max_tokens=300, temperature=0) or "").strip()
            if why_ok(t, facts, banned, names): return {"text": t, "source": "ai"}
        except Exception as e: print("plain-English text from AI not used:", str(e)[:100])
    return {"text": base, "source": "template"}


# ---------- frequency and dates ----------
WEEKDAYS = {1: [2], 2: [1, 3], 3: [0, 2, 4], 4: [0, 1, 3, 4], 5: [0, 1, 2, 3, 4], 6: [0, 1, 2, 3, 4, 5], 7: [0, 1, 2, 3, 4, 5, 6]}   # 0=Monday

def frequency(settings, is_med):
    s = settings or {}; lim, note = {}, []
    mx, rv, pd = (_num(s.get(k)) for k in ("max_posts_per_week", "review_capacity_per_week", "posts_per_day_cap"))
    per_day = 1 if is_med else int(pd) if pd and pd >= 1 else 1
    if is_med: per_day = 1
    lim["medical daily cap"] = 7 * per_day if is_med else None
    lim["daily cap"] = 7 * per_day
    lim["owner maximum"] = None if mx is None else int(mx)
    lim["review capacity"] = None if rv is None else int(rv)
    known = {k: v for k, v in lim.items() if v is not None}
    if lim["owner maximum"] is None and lim["review capacity"] is None:
        n, binding = 1, "default"; note.append(f"Weekly limits are not set ({NA}); planning 1 post a week until they are.")
    else:
        binding = min(known, key=lambda k: known[k]); n = max(0, min(known.values()))
    plain = {"owner maximum": "your weekly maximum", "review capacity": "how many posts can be reviewed each week", "medical daily cap": "the rule of one medical post a day",
             "daily cap": "the daily limit", "default": "a safe starting default"}[binding]
    return {"per_week": n, "per_day": per_day, "limits": lim, "binding": binding, "plain": f"{n} post(s) a week, set by {plain}."}

def schedule_dates(freq, weeks, today, taken, publish_weekdays=None):
    """Free (week_start, date) slots, oldest first. `taken` = {date: count} for dates that already hold a plan item."""
    slots, n, per_day = [], freq["per_week"], freq["per_day"]
    if n <= 0: return slots
    start = today + dt.timedelta(days=1); monday = start - dt.timedelta(days=start.weekday())
    for w in range(weeks):
        ws = monday + dt.timedelta(weeks=w)
        days = sorted({int(x) for x in publish_weekdays if 0 <= int(x) <= 6}) if publish_weekdays else WEEKDAYS[min(n, 7)]
        week_dates = [ws + dt.timedelta(days=x) for x in days]
        have = sum(taken.get(ws + dt.timedelta(days=x), 0) for x in range(7)); need = n - have
        for rep in range(per_day):
            for dd in week_dates:
                if need <= 0: break
                if dd < start or taken.get(dd, 0) + sum(1 for s in slots if s[1] == dd) >= per_day: continue
                slots.append((ws, dd)); need -= 1
    return sorted(slots, key=lambda s: s[1])


# ---------- the plan ----------
def build(site_id, weeks=4, today=None, use_llm=True):
    """Returns {items, skipped, frequency, gaps, reason}. Does not write anything."""
    today = today or dt.date.today(); gaps = []
    d = load(site_id, gaps); site = d["site"]; med = medical(site)
    fr = frequency(d["settings"], med)
    res = {"site_id": site_id, "frequency": fr, "items": [], "skipped": [], "gaps": gaps, "reason": None, "medical": med}
    if not d["kw"] and not d["pages"]:
        res["reason"] = "No competitor data has been uploaded yet. Upload competitor pages or keywords and the plan will be built from them."; return res
    if fr["per_week"] <= 0:
        res["reason"] = "Your weekly posting limit is 0, so nothing was planned. Raise it in Settings to get a plan."; return res
    banned = list(site.get("banned_terms") or [])
    names = competitor_names({r.get("competitor_domain") or r.get("competitor") for r in d["kw"] + d["pages"] if (r.get("competitor_domain") or r.get("competitor"))}, site.get("competitor_names"))
    cands, res["skipped"] = candidates(d, names, banned); res["skipped"] = [{"keyword": k, "reason": r} for k, r in res["skipped"]]
    topics, pages_stats = existing_topics(d), own_pages(d)
    qstats = {norm(r.get("query")): r for r in d["gsc_q"] if r.get("query")}
    scored = []
    for c in cands:
        kt = tokens(c["keyword"]); hit = next((t for t in topics if conflict(kt, t[1])), None)
        if hit:
            res["skipped"].append({"keyword": c["keyword"], "reason": f"We already cover this ({hit[0]})" if hit[3] == "page" else f"Already planned or decided ({hit[0]})"}); continue
        rel = next((t for t in topics if t[3] == "page" and t[2] and related(kt, t[1])), None)
        q = qstats.get(c["keyword"]); own = None
        if q and _num(q.get("impressions")): own = {"impressions": int(_num(q["impressions"])), "position": _num(q.get("position")), "clicks": int(_num(q.get("clicks")) or 0)}
        ptype, intent = infer(c["keyword"], c["hint"])
        sc, used = score_one(c, own, intent)
        scored.append({"c": c, "kt": kt, "own": own, "rel": rel, "ptype": ptype, "intent": intent, "score": sc, "used": used})
    scored.sort(key=lambda s: (-s["score"], -(s["c"]["volume"] or 0), s["c"]["keyword"]))
    chosen = []
    for s in scored:            # two new topics must not compete with each other either
        dup = next((x for x in chosen if conflict(s["kt"], x["kt"])), None)
        if dup: res["skipped"].append({"keyword": s["c"]["keyword"], "reason": f"Too close to another planned topic ({dup['c']['keyword']})"}); continue
        chosen.append(s)
    taken = defaultdict(int)
    for p in d["plan"]:
        if p.get("status") in ACTIVE + ("changed",) and p.get("publish_date"): taken[dt.date.fromisoformat(str(p["publish_date"])[:10])] += 1
    slots = schedule_dates(fr, weeks, today, taken, (d["settings"] or {}).get("publish_weekdays"))
    for s, (ws, day) in zip(chosen, slots):
        c = s["c"]; rel_url = s["rel"][2] if s["rel"] else None; rel_stats = pages_stats.get(rel_url) if rel_url else None
        title = make_title(c["keyword"], s["ptype"])
        bad = unsafe_text(title, banned, names)
        if bad: res["skipped"].append({"keyword": c["keyword"], "reason": "Title " + bad}); continue
        item = {"site_id": site_id, "week_start": str(ws), "publish_date": str(day), "title": title, "primary_keyword": c["keyword"], "post_type": s["ptype"], "intent": s["intent"],
                "score": s["score"], "confidence": confidence(c, s["own"]), "evidence": evidence(c, s["own"], urlparse(rel_url).path if rel_url else None, rel_stats),
                "volume": c["volume"] and int(c["volume"]), "difficulty": c["difficulty"] if c["difficulty"] is None else int(round(c["difficulty"])), "est_traffic": c["traffic"] and int(c["traffic"]),
                "source_url": None, "status": "suggested", "reason": None}
        w = why_text(item, site_id, banned, names, use_llm); w["score_parts"] = s["used"]; item["why"] = w
        res["items"].append(item)
    for s in chosen[len(slots):]: res["skipped"].append({"keyword": s["c"]["keyword"], "reason": "Good topic, but no free publishing day in this plan window"})
    if not res["items"] and not res["reason"]:
        res["reason"] = "Every topic in the competitor data is already covered on your site, so there is nothing new to plan right now." if cands or d["kw"] else "No usable topics were found in the competitor data."
    return res

def generate(site_id, weeks=4, today=None, use_llm=True, save=True):
    """Build the plan and save it. Old suggestions are replaced; anything the owner already decided is kept."""
    try: res = build(site_id, weeks, today, use_llm)
    except Exception as e:
        status_note(site_id, "failed", "plan_failed", "The content plan could not be built: " + _plain(e), "Try again in a few minutes. If it keeps happening, contact support.", "contentplan"); raise
    if not save: return res
    if res["reason"] and not res["items"]:
        status_note(site_id, "waiting", "plan_empty", res["reason"], "Upload competitor data, then build the plan again." if "uploaded" in res["reason"] else "", "contentplan"); return res
    try:
        _delete("content_plan", {"site_id": site_id, "status": "suggested"})
        rows = [{**i, "created_at": _now()} for i in res["items"]]
        if rows: res["saved"] = sb.insert("content_plan", rows)
    except Exception as e:      # saving failed: say so in plain English on the Status page, then let the caller see the error too
        status_note(site_id, "failed", "plan_failed", "The content plan could not be saved: " + _plain(e), "Try again in a few minutes. If it keeps happening, contact support.", "contentplan"); raise
    status_note(site_id, "ok", None, f"Plan built: {len(rows)} topic(s) ready for your review.", "", "contentplan")
    return res

def _plain(e):
    try:
        from .failure_reasons import explain
        return explain(e)[1]
    except Exception: return str(e)[:160] or "an unexpected problem"

def status_note(site_id, state, code, plain, fix, action):
    """Best effort: the status agent's task_status table. Never blocks the plan."""
    try: sb.insert("task_status", [{"site_id": site_id, "task": "content_plan", "label": "The content plan was not built" if state != "ok" else None, "state": state, "reason_code": code,
                                    "reason_plain": plain, "fix_hint": fix or None, "retry_action": action if state == "failed" else None, "created_at": _now()}])
    except Exception as e: print("status not written:", str(e)[:80])


# ---------- owner decisions ----------
def _item(plan_id):
    r = sb.select("content_plan", id=f"eq.{plan_id}")
    if not r: raise ValueError("That plan item no longer exists.")
    return r[0]

def approve(plan_id, today=None):
    """Owner approves: creates a content idea with status 'approved' (the existing writer drafts it; the reviewer gate is unchanged). Safe to call twice."""
    it = _item(plan_id)
    if it.get("idea_id"): return it["idea_id"]
    if it["status"] not in ("suggested", "changed"): raise ValueError(f"This item is already '{it['status']}' and cannot be approved again.")
    why = (it.get("why") or {}).get("text") if isinstance(it.get("why"), dict) else it.get("why")
    site = (sb.select("sites", id=f"eq.{it['site_id']}") or [{}])[0]
    bad = unsafe_text(it["title"], site.get("banned_terms") or [])
    if bad:
        reason = f"The title {bad}. Please change the title before approving."
        sb.update("content_plan", {"id": plan_id}, {"reason": reason}); raise ValueError(reason)
    try:
        have = next((i for i in sb.select("content_ideas", site_id=f"eq.{it['site_id']}", select="id,status,primary_keyword") if norm(i.get("primary_keyword")) == norm(it["primary_keyword"])), None)
        if have:        # the idea exists already: never create a second one
            idea_id = have["id"]
            if have.get("status") in ("suggested", "rejected", "skipped"): sb.update("content_ideas", {"id": idea_id}, {"status": "approved", "title": it["title"], "decided_at": _now()})
        else:
            row = {"site_id": it["site_id"], "title": it["title"][:200], "primary_keyword": it["primary_keyword"], "secondary_keywords": it.get("secondary_keywords") or [], "post_type": it.get("post_type"),
                   "intent": it.get("intent"), "source_url": it.get("source_url"), "volume": it.get("volume"), "kd": it.get("difficulty"), "est_traffic": it.get("est_traffic"),
                   "why": (why or "")[:300], "status": "approved", "decided_at": _now()}
            idea_id = sb.insert("content_ideas", [row])[0]["id"]
    except Exception as e:
        reason = "Your approval could not be saved: " + _plain(e); sb.update("content_plan", {"id": plan_id}, {"reason": reason})
        status_note(it["site_id"], "failed", "approve_failed", reason, "Press Approve again.", None); raise
    sb.update("content_plan", {"id": plan_id}, {"status": "approved", "idea_id": idea_id, "reason": None, "updated_at": _now()})
    return idea_id

def skip(plan_id, reason=None):
    it = _item(plan_id)
    if it["status"] not in ("suggested", "changed"): raise ValueError(f"This item is already '{it['status']}'.")
    sb.update("content_plan", {"id": plan_id}, {"status": "skipped", "reason": (reason or "Skipped by the owner.")[:300], "updated_at": _now()})

def change(plan_id, title=None, publish_date=None):
    """Owner edits the title and/or the day. The edit is checked against the same claim rules."""
    it = _item(plan_id); upd = {"status": "changed", "updated_at": _now()}
    if it["status"] not in ("suggested", "changed"): raise ValueError(f"This item is already '{it['status']}'.")
    if title:
        site = (sb.select("sites", id=f"eq.{it['site_id']}") or [{}])[0]; bad = unsafe_text(title, site.get("banned_terms") or [])
        if bad: raise ValueError(f"That title {bad}. Please reword it.")
        upd["title"] = title.strip()[:200]
    if publish_date:
        day = dt.date.fromisoformat(str(publish_date)); upd["publish_date"] = str(day); upd["week_start"] = str(day - dt.timedelta(days=day.weekday()))
    sb.update("content_plan", {"id": plan_id}, upd)


# ---------- CLI ----------
def show(res):
    fr = res["frequency"]; print("How often:", fr["plain"])
    for i in res["items"]:
        print(f"\n{i['publish_date']}  [{i['confidence']}]  score {i['score']}  {i['title']}\n    keyword: {i['primary_keyword']}  ({i['post_type']}, {i['intent']})\n    why: {i['why']['text']}")
    if res["reason"]: print("\nNote:", res["reason"])
    for g in res["gaps"]: print("Data gap:", g)
    if res["skipped"]: print(f"\nLeft out ({len(res['skipped'])}):"); [print(" -", s["keyword"], "|", s["reason"]) for s in res["skipped"][:25]]

def main(argv=None):
    ap = argparse.ArgumentParser(prog="seo_agent.planner", description="Build or update a site's content plan")
    ap.add_argument("--site", required=True); ap.add_argument("--weeks", type=int, default=4); ap.add_argument("--no-ai", action="store_true", help="use the built-in wording only")
    ap.add_argument("--preview", action="store_true", help="show the plan without saving it"); ap.add_argument("--approve", type=int); ap.add_argument("--skip", type=int); ap.add_argument("--reason")
    ap.add_argument("--json", action="store_true"); a = ap.parse_args(argv)
    if a.approve: print("approved; content idea id:", approve(a.approve)); return 0
    if a.skip: skip(a.skip, a.reason); print("skipped"); return 0
    if a.site == "all":
        from . import run as _r
        _r.each("all", lambda s: generate(s, a.weeks, use_llm=not a.no_ai, save=not a.preview), kinds=("wordpress", "static", "html")); return 0
    res = generate(a.site, a.weeks, use_llm=not a.no_ai, save=not a.preview)
    print(json.dumps(res, indent=2, default=str)) if a.json else show(res)
    return 0

if __name__ == "__main__": sys.exit(main())
