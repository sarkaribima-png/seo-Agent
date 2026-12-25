"""Plan engine: turns competitor data + our own pages/Search Console data + the owner's settings into a ranked, dated content plan.
    python -m seo_agent.planner --site kalosa [--weeks 4] [--no-ai] [--preview]
    python -m seo_agent.planner --site kalosa --approve 12      # owner said yes: creates an approved content idea (the writer picks it up)
    python -m seo_agent.planner --site kalosa --skip 12 --reason "not relevant"
Rules (see CONTRACT): numbers come only from the database, missing data is written as DATA NOT AVAILABLE, never guessed.
No competitor names, ranking or guarantee words in titles or in the 'why' text. Which phrases are good enough is decided in topics.py: when unsure, a phrase is left out.
Approving only creates an idea; nothing is published without a person approving the post."""
import re, sys, json, math, argparse, unicodedata, datetime as dt
from collections import defaultdict
from urllib.parse import urlparse
from . import sb
from . import topics as T

NA = "DATA NOT AVAILABLE"
ACTIVE = ("approved", "drafting", "in_review", "scheduled", "published")      # plan items that already use a publishing slot / topic
SKIP_PATH = re.compile(r"/(category|tag|author|page|feed|wp-content|wp-json)(/|$)")
STOP = set("a an the in on of for to and or is are was be do does did how what why when which who can i my me you your with at by from as it its this that vs versus near me about".split())
# words that must never reach publishable text (titles / why): ranking, superiority and result-guarantee claims
CLAIM = re.compile(r"(?i)(\bbest\b|\btop\b|\bno\.? ?1\b|#\s?1\b|\bnumber one\b|\bleading\b|\bguarantee[sd]?\b|\b100\s?%|\bcheapest\b|\bpainless\b|\bscarless\b|\bfda\b|\bpermanent cure\b|\bcure[sd]?\b)")
MEDICAL = re.compile(r"(?i)medical|clinic|doctor|surg|derma|dental|health|hospital|plastic|gyne|cosmetic|hair transplant")
W = {"volume": 30, "traffic": 15, "difficulty": 25, "competitors": 10, "own": 10, "intent": 10, "decision": 20}   # score weights; renormalised over the parts that have data
MIN_VOLUME = 50         # fewer searches a month than this is not worth a post (only when the number is known)
PER_SUBJECT = (2, 3)    # at most this many posts on one treatment in one plan: without / with focus words
MAX_SECONDARY = 10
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
    """Lower case words only, for comparing phrases. Letters, digits and vowel signs of every script count (an English phrase gives what it always gave)."""
    t = (text or "").lower()
    if not t.isascii(): t = "".join(c if unicodedata.category(c)[0] in "LM" or unicodedata.category(c) == "Nd" else " " for c in re.sub("[\u200b-\u200d\u2060\ufeff]", "", unicodedata.normalize("NFC", t)))
    else: t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()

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

title_case = T.title_case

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

def make_title(keyword, post_type, city=None, used=(), known=False):
    return T.title_for(keyword, post_type, city, used, known)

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


def own_texts(d):
    """Titles and page addresses of our own website, as plain words."""
    return [p.get("title") or "" for p in d["posts"] if p.get("status") == "published"] + sorted({slug_text(r.get("page")) for r in d["gsc"] if r.get("page")})

def site_city(d):
    """The clinic's own city, only from what the site data says; None when we do not know. The Google-position check location has a default
    (Gurgaon) that nobody may have chosen, so it only counts when our own pages name the same city."""
    site = d["site"]; nap = site.get("nap")
    for txt in (site.get("location"), json.dumps(nap) if isinstance(nap, (dict, list)) else nap):
        c = T.city_in(str(txt or ""))
        if c: return c
    c = T.city_in(site.get("serp_location")); return c if c and any(c in T.places(t) for t in own_texts(d)) else None

def plastic(d):
    """Is this a plastic / cosmetic surgery site? From its own description, else from what its own pages are about."""
    site = d["site"]
    if T.is_plastic(" ".join(str(site.get(k) or "") for k in ("niche", "domain", "brand_name"))): return True
    return len({T.subject(t) for t in own_texts(d)} - {None}) >= 3

def owner_chosen(d_plan):
    """Ids of 'suggested' rows that are really the owner's decision: a topic he typed himself, or one he swapped in (the dashboard marks the
    old topic 'changed' and gives its date to the new one from the same plan). Building the plan again must not throw these away."""
    def at(r):
        try: return dt.datetime.fromisoformat(str(r.get("created_at")).replace("Z", "+00:00")).replace(tzinfo=None)
        except ValueError: return None
    out = set(); gone = [r for r in d_plan if r.get("status") == "changed" and r.get("publish_date")]
    for r in d_plan:
        if r.get("status") != "suggested": continue
        w = r.get("why") if isinstance(r.get("why"), dict) else {}
        same = lambda g: str(g["publish_date"]) == str(r.get("publish_date")) and at(g) and at(r) and abs((at(g) - at(r)).total_seconds()) < 60
        if (w.get("reason") and not w.get("text")) or any(same(g) for g in gone): out.add(r.get("id"))
    return out

def existing_topics(d):
    """Everything we already cover or decided about: [(label, tokens, url, kind)]. An idea nobody decided on yet ('suggested') does not block a topic."""
    out = []; idea_kw = {i.get("id"): i.get("primary_keyword") for i in d["ideas"]}; mine = owner_chosen(d["plan"])
    for p in d["posts"]:
        if p.get("status") in ("rejected", "failed"): continue
        for txt in (p.get("primary_keyword") or idea_kw.get(p.get("idea_id")), p.get("title"), slug_text(p.get("publish_url")), (p.get("slug") or "").replace("-", " ")):
            if txt: out.append((p.get("title") or txt, tokens(txt), p.get("publish_url"), "page", T.classify(txt)))
    seen = {e[2] for e in out if e[2]}
    for r in d["gsc"]:
        u = r.get("page")
        if u and u not in seen:
            seen.add(u); s = slug_text(u)
            if s: out.append((s, tokens(s), u, "page", T.classify(s)))
    for i in d["ideas"]:
        if i.get("status") == "suggested": continue
        for txt in (i.get("primary_keyword"), i.get("title")):
            if txt: out.append((i.get("title") or txt, tokens(txt), None, "idea", T.classify(txt)))
    for p in d["plan"]:
        if (p.get("status") in ACTIVE + ("skipped", "changed") or p.get("id") in mine) and p.get("primary_keyword"):
            out.append((p.get("title") or p["primary_keyword"], tokens(p["primary_keyword"]), None, "plan", T.classify(p["primary_keyword"])))
    return [e for e in out if e[1]]

def covers(kt, key, t):
    """Does something we already have (t) answer this phrase? When both name a known treatment and question, those decide; else the wording does."""
    if key and t[4]: return key == t[4] or (len(kt) >= 3 and key[0] == t[4][0] and kt <= t[1])
    return conflict(kt, t[1])

def own_pages(d):
    """url -> {impressions, position, clicks} over the data we hold (impression-weighted position)."""
    agg = defaultdict(lambda: [0.0, 0.0, 0.0])
    for r in d["gsc"]:
        i = _num(r.get("impressions")) or 0; a = agg[r.get("page")]
        a[0] += i; a[1] += (_num(r.get("position")) or 0) * i; a[2] += _num(r.get("clicks")) or 0
    return {u: {"impressions": int(a[0]), "position": round(a[1] / a[0], 1) if a[0] else None, "clicks": int(a[2])} for u, a in agg.items()}

def candidates(d, names, banned, med=False, city=None):
    """Group competitor rows into one candidate per search phrase. Returns (cands, skipped)."""
    page_traffic = {}
    for p in d["pages"]:
        if SKIP_PATH.search("/" + urlparse(p.get("url") or "").path.strip("/") + "/"): continue
        page_traffic[p.get("url")] = _num(p.get("traffic"))
    by, skipped = {}, []; ranked = lambda r: _num(r.get("position")) is not None or bool(r.get("url")) or (_num(r.get("traffic")) or 0) > 0
    def get(k, hint=None):
        key = norm(k); c = by.setdefault(key, {"keyword": key, "volume": None, "difficulty": [], "position": None, "domains": set(), "urls": set(), "traffic": None, "hint": {}, "branded": False})
        return c
    for r in d["kw"]:
        if med and r.get("keyword") and re.search(r"[^\x00-\x7f]", r["keyword"]):
            why = T.reject(r["keyword"], city)
            if why: skipped.append((r["keyword"], why)); continue
        if not norm(r.get("keyword")): continue
        c = get(r["keyword"]); v = _num(r.get("volume")); dff = _num(r.get("difficulty") if r.get("difficulty") is not None else r.get("kd")); pos = _num(r.get("position"))
        if v is not None: c["volume"] = max(c["volume"] or 0, v)
        if dff is not None: c["difficulty"].append(dff)
        if pos is not None: c["position"] = pos if c["position"] is None else min(c["position"], pos)
        dom = r.get("competitor_domain") or r.get("competitor")
        if dom and ranked(r): c["domains"].add(dom)          # a phrase the competitor lost is still a real search, but no proof that he ranks
        if r.get("url"): c["urls"].add(r["url"])
        c["branded"] = c["branded"] or bool(r.get("branded"))
        for f in ("informational", "commercial"): c["hint"][f] = c["hint"].get(f) or bool(r.get(f))
    for p in d["pages"]:
        if SKIP_PATH.search("/" + urlparse(p.get("url") or "").path.strip("/") + "/") or not norm(p.get("top_keyword")): continue
        if med and T.reject(p["top_keyword"], city) and re.search(r"[^\x00-\x7f]", p["top_keyword"]): continue
        c = get(p["top_keyword"]); dom = p.get("competitor_domain") or p.get("competitor")
        if dom: c["domains"].add(dom)
        if p.get("url"): c["urls"].add(p["url"])
        tv = _num(p.get("top_kw_volume"))
        if tv is not None: c["volume"] = max(c["volume"] or 0, tv)
    out = []
    for c in by.values():
        ts = [page_traffic[u] for u in c["urls"] if page_traffic.get(u) is not None]
        c["traffic"] = max(ts) if ts else None
        c["difficulty"] = round(sum(c["difficulty"]) / len(c["difficulty"]), 1) if c["difficulty"] else None
        k = c["keyword"]
        if len(k.split()) < 2 and len(k) < 8: skipped.append((k, "too short to be a clear topic")); continue
        if c["branded"]: skipped.append((k, "a brand search, not a topic")); continue
        why = unsafe_text(k, banned, names)
        if why: skipped.append((k, why)); continue
        why = T.reject(k, city) if med else None
        if why: skipped.append((k, why)); continue
        out.append(c)
    return out, skipped


def group(cands, topics, clinic):
    """One post per question a patient has. Close wordings ('breast reduction price', 'cost of breast reduction surgery') become one topic: the phrase
    with the most searches leads and the others go to 'variants'. Every number stays with its own phrase; volumes are never added up."""
    out, skipped, by = [], [], {}
    for c in cands:
        key = T.classify(c["keyword"]) if clinic else None
        if clinic and not key: skipped.append((c["keyword"], "Too general, or not about a treatment we know a clinic like this offers")); continue
        c.update(key=key, variants=[], subject=key and key[0], decision=T.value(c["keyword"], key and key[0]) if clinic else None)
        by.setdefault(key or ("phrase", c["keyword"]), []).append(c)
    for key, g in by.items():
        g.sort(key=lambda c: (-(c["volume"] or 0), len(c["keyword"]), c["keyword"]))
        main, main["variants"] = g[0], g[1:]
        if main["volume"] is not None and main["volume"] < MIN_VOLUME and clinic:
            skipped += [(c["keyword"], f"Too few searches (fewer than {MIN_VOLUME} a month)") for c in g]; continue
        if clinic and key[0] in T.NEEDS_OWN_PAGE and not any(t[3] == "page" and t[4] and t[4][0] in T.NEEDS_OWN_PAGE for t in topics):
            skipped += [(c["keyword"], "Your website does not mention hair treatments, so we are not sure you offer them") for c in g]; continue
        out.append(main)
    return out, skipped


# ---------- scoring ----------
def _log(v, top): return min(1.0, math.log10(1 + max(v, 0)) / top)

def score_one(c, own, intent):
    parts, have = {}, {}
    if c["volume"] is not None: parts["volume"] = _log(c["volume"], 4)
    if c["traffic"] is not None: parts["traffic"] = _log(c["traffic"], 4)
    if c["difficulty"] is not None: parts["difficulty"] = max(0.0, 1 - c["difficulty"] / 100)
    if c["domains"] or c.get("decision") is not None: parts["competitors"] = min(1.0, len(c["domains"]) / 3)
    if own and own.get("impressions"):
        pos = own.get("position"); fit = 0.5 if pos is None else (1.0 if 8 <= pos <= 30 else 0.5 if pos > 30 else 0.3)
        parts["own"] = 0.7 * _log(own["impressions"], 3.5) + 0.3 * fit
    if c.get("decision") is not None: parts["decision"] = c["decision"]          # clinics: does it help somebody who is deciding on a treatment?
    else: parts["intent"] = INTENT_W.get(intent, 0.5)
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
    others = [v for v in c.get("variants", []) if v["volume"] and "boob" not in v["keyword"]][:5]
    ev = [{"label": "Search phrase", "value": c["keyword"], "source": "competitor keyword data"},
          {"label": "Monthly searches", "value": f(c["volume"]), "source": "competitor keyword data"},
          {"label": "Difficulty (0-100, lower is easier)", "value": f(c["difficulty"], "{:.0f}"), "source": "competitor keyword data"},
          {"label": "Visits to the most-visited competing page per month", "value": f(c["traffic"]), "source": "competitor page data"},
          {"label": "Competing sites ranking for it", "value": str(len(c["domains"])) if c["domains"] else NA, "source": "competitor data"},
          {"label": "Best competing position", "value": f(c["position"], "{:.0f}"), "source": "competitor keyword data"}]
    if others: ev.append({"label": "Close phrases covered by the same post (searches each)", "value": "; ".join(f"{v['keyword']} ({v['volume']:,.0f})" for v in others), "source": "competitor keyword data"})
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
    if real("Monthly searches"): s.append(f"About {e['Monthly searches']} searches a month for \"{e.get('Search phrase', item.get('primary_keyword', ''))}\".")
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


TITLE_SYS = ("You improve blog titles for a clinic website. For each item you get the search phrase and a draft title. Return a JSON object that maps each id to one title, nothing else. "
             "Rules: at most 60 characters; plain English a patient understands; keep the treatment name and the same question as the draft; natural headline capitals; no numbers, no promises, "
             "no praise of the clinic; never add a place, price, result or claim that is not in the draft; do not use the words guide, ultimate, best, top, safe, guaranteed. If the draft is already good, return it unchanged.")

def title_ok(title, draft, clinic, city, banned, names):
    """Strict: an AI title must ask the same question about the same treatment as the checked draft, and add nothing."""
    t = title if isinstance(title, str) else ""
    if not 25 <= len(t) <= T.TITLE_MAX or t != t.strip() or not re.fullmatch(r"[A-Za-z][A-Za-z ,:?'&()-]*[A-Za-z?)]", t) or t.isupper(): return False
    if unsafe_text(t, banned, names) or re.search(r"(?i)\b(guide|ultimate|safe|proven|perfect|miracle|amazing|secrets?|you won't|affordable|expert)\b", t): return False
    if T.places(t) - T.places(draft): return False
    if clinic and (T.reject(t, city) or T.classify(t) != T.classify(draft)): return False
    return len(tokens(t.split(":")[0]) & tokens(draft)) >= min(2, len(tokens(draft)))

def ai_titles(items, site_id, clinic, city, banned, names):
    """One call for all titles. Any title that fails a check keeps its built-in wording."""
    try:
        from . import llm
        got = llm.ask_json(TITLE_SYS, json.dumps([{"id": str(n), "phrase": i["primary_keyword"], "draft": i["title"]} for n, i in enumerate(items)]), agent="planner", site_id=site_id, max_tokens=1200, temperature=0)
        if not isinstance(got, dict): return
        used = {i["title"].lower() for i in items}
        for n, i in enumerate(items):
            t = got.get(str(n))
            if t and t != i["title"] and title_ok(t, i["title"], clinic, city, banned, names) and t.lower() not in used: used.add(t.lower()); i["title"] = t
    except Exception as e: print("AI titles not used:", str(e)[:100])


# ---------- frequency and dates ----------
WEEKDAYS = {1: [2], 2: [1, 3], 3: [0, 2, 4], 4: [0, 1, 3, 4], 5: [0, 1, 2, 3, 4], 6: [0, 1, 2, 3, 4, 5], 7: [0, 1, 2, 3, 4, 5, 6]}   # 0=Monday

def frequency(settings, is_med=False):
    """The owner's two limits (posts a week, posts a day) are the only limits, for clinics too. No owner row: 1 a week, 1 a day."""
    s = settings or {}; mx, pd = _num(s.get("max_posts_per_week")), _num(s.get("posts_per_day_cap"))
    per_day = int(pd) if pd and pd >= 1 else 1
    lim = {"owner maximum": None if mx is None else int(mx), "daily cap": 7 * per_day}
    if mx is None: n, binding = 1, "default"
    else: binding = min((k for k in lim), key=lambda k: lim[k]); n = max(0, lim[binding])
    plain = {"owner maximum": "your weekly maximum", "daily cap": "your daily limit", "default": "a safe starting default"}[binding]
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
    d = load(site_id, gaps); site = d["site"]; med = medical(site); city = site_city(d) if med else None; clinic = med and plastic(d)
    fr = frequency(d["settings"], med); focus = T.Focus((d["settings"] or {}).get("focus")); mine = owner_chosen(d["plan"])
    res = {"site_id": site_id, "frequency": fr, "items": [], "skipped": [], "gaps": gaps, "reason": None, "medical": med, "city": city, "focus": focus.text or None,
           "replaces": [p["id"] for p in d["plan"] if p.get("status") == "suggested" and p.get("id") not in mine]}
    if not d["kw"] and not d["pages"]:
        res["reason"] = "No competitor data has been uploaded yet. Upload competitor pages or keywords and the plan will be built from them."; return res
    if fr["per_week"] <= 0:
        res["reason"] = "Your weekly posting limit is 0, so nothing was planned. Raise it in Settings to get a plan."; return res
    banned = list(site.get("banned_terms") or [])
    names = competitor_names({r.get("competitor_domain") or r.get("competitor") for r in d["kw"] + d["pages"] if (r.get("competitor_domain") or r.get("competitor"))}, site.get("competitor_names"))
    if focus:            # words outside the owner's focus are set aside first; the plan is never filled up with them
        d["kw"], off = [r for r in d["kw"] if focus.match(r.get("keyword"))], [r.get("keyword") for r in d["kw"] if not focus.match(r.get("keyword"))]
        d["pages"] = [p if focus.match(p.get("top_keyword")) else {**p, "top_keyword": None} for p in d["pages"]]
        res["skipped"] = [{"keyword": k, "reason": f"Outside your focus ({focus.text})"} for k in off if k]
    left = lambda pairs: res["skipped"].extend({"keyword": k, "reason": r} for k, r in pairs)
    cands, sk = candidates(d, names, banned, med, city); left(sk)
    topics, pages_stats = existing_topics(d), own_pages(d)
    cands, sk = group(cands, topics, clinic); left(sk); usable = len(cands)
    qstats = {norm(r.get("query")): r for r in d["gsc_q"] if r.get("query")}
    offered = {t[4][0] for t in topics if t[3] == "page" and t[4]}
    scored = []
    for c in cands:
        kt = tokens(c["keyword"]); hit = next((t for t in topics if covers(kt, c["key"], t)), None)
        if hit:
            left([(c["keyword"], f"We already cover this ({hit[0]})" if hit[3] == "page" else f"Already planned or decided ({hit[0]})")]); continue
        rel = next((t for t in topics if t[3] == "page" and t[2] and (related(kt, t[1]) or (clinic and t[4] and t[4][0] == c["subject"]))), None)
        q = qstats.get(c["keyword"]); own = None
        if q and _num(q.get("impressions")): own = {"impressions": int(_num(q["impressions"])), "position": _num(q.get("position")), "clicks": int(_num(q.get("clicks")) or 0)}
        ptype, intent = infer(c["keyword"], c["hint"])
        if clinic: ptype = T.post_type(c["keyword"], c["subject"])
        sc, used = score_one(c, own, intent)
        if clinic and c["subject"] in offered: sc = round(min(100.0, sc + 5), 1)      # a treatment our own pages already present
        scored.append({"c": c, "kt": kt, "own": own, "rel": rel, "ptype": ptype, "intent": intent, "score": sc, "used": used})
    scored.sort(key=lambda s: (-s["score"], -(s["c"]["volume"] or 0), s["c"]["keyword"]))
    chosen, per, most = [], defaultdict(int), PER_SUBJECT[1 if focus else 0]
    while scored:
        if clinic:              # variety: each earlier post on the same treatment or the same question (cost, recovery ...) makes the next one a little less urgent
            now = lambda s: s["score"] - 5 * per[s["c"]["subject"]] - 3 * per["?" + s["c"]["key"][1]]
            s = max(scored, key=now); s["score_now"] = round(max(0.0, now(s)), 1)
        else: s = scored[0]
        scored.remove(s); c = s["c"]
        # two new topics must not compete with each other either (clinic topics were already grouped by treatment and question)
        dup = None if clinic else next((x for x in chosen if conflict(s["kt"], x["kt"])), None)
        if dup: dup["c"]["variants"] += [c, *c["variants"]]; continue
        if clinic: s["score"] = s["score_now"]
        if clinic and per[c["subject"]] >= most: left([(c["keyword"], f"Good topic, kept for a later plan: this one already has {most} posts on {c['subject']}")]); continue
        per[c["subject"]] += 1; chosen.append(s)
        if clinic: per["?" + c["key"][1]] += 1
    taken = defaultdict(int)         # 'changed' = the owner swapped that topic out, so its day is free again
    for p in d["plan"]:
        if (p.get("status") in ACTIVE or p.get("id") in mine) and p.get("publish_date"): taken[dt.date.fromisoformat(str(p["publish_date"])[:10])] += 1
    scored = chosen
    want = _num((d["settings"] or {}).get("prepare_count")) or 3 if "prepare_count" in (d["settings"] or {}) else 0
    slots = schedule_dates(fr, weeks, today, taken, d["settings"].get("publish_weekdays"))
    while len(slots) < want and weeks < 26: weeks += 1; slots = schedule_dates(fr, weeks, today, taken, d["settings"].get("publish_weekdays"))   # enough dated topics for "How many posts?"
    endings, planned, free = [], [], iter(slots)
    for s in chosen:
        c = s["c"]; title = make_title(c["keyword"], s["ptype"], city, endings, clinic); bad = unsafe_text(title, banned, names)
        if bad: left([(c["keyword"], "Title " + bad)]); continue
        slot = next(free, None)
        if not slot: left([(c["keyword"], "Good topic, but no free publishing day in this plan window")]); continue
        endings.append(title.split(":")[-1].strip()); planned.append((s, slot, title))
    for s, (ws, day), title in planned:
        c = s["c"]; rel_url = s["rel"][2] if s["rel"] else None; rel_stats = pages_stats.get(rel_url) if rel_url else None
        c["variants"].sort(key=lambda v: -(v["volume"] or 0))
        fit = [v for v in c["variants"] if "boob" not in v["keyword"]][:MAX_SECONDARY]         # slang counts as the same search, but the writer should not repeat it
        left([(v["keyword"], f"Same topic as '{c['keyword']}'") for v in c["variants"] if v not in fit])
        res["items"].append({"site_id": site_id, "week_start": str(ws), "publish_date": str(day), "title": title, "primary_keyword": c["keyword"], "secondary_keywords": [v["keyword"] for v in fit],
                "post_type": s["ptype"], "intent": s["intent"], "score": s["score"], "confidence": confidence(c, s["own"]), "evidence": evidence(c, s["own"], urlparse(rel_url).path if rel_url else None, rel_stats),
                "volume": c["volume"] and int(c["volume"]), "difficulty": c["difficulty"] if c["difficulty"] is None else int(round(c["difficulty"])), "est_traffic": c["traffic"] and int(c["traffic"]),
                "source_url": None, "status": "suggested", "reason": None, "_parts": s["used"]})
    if use_llm and res["items"]: ai_titles(res["items"], site_id, clinic, city, banned, names)
    for item in res["items"]:
        parts = item.pop("_parts"); item["why"] = {**why_text(item, site_id, banned, names, use_llm), "score_parts": parts}
    if not res["items"]:
        if focus and not d["kw"] and not any(p.get("top_keyword") for p in d["pages"]):
            res["reason"] = f"Nothing in the uploaded data matches your focus ({focus.text}). Change the focus words, or upload data about this subject."
        elif usable and fr["per_week"] > 0 and scored: res["reason"] = "Good topics were found, but every publishing day in this plan is already taken."
        elif usable: res["reason"] = ("Every good topic " + (f"for your focus ({focus.text})" if focus else "in the competitor data") + " is already covered on your site or already decided, so there is nothing new to plan right now.")
        else: res["reason"] = "None of the uploaded search phrases is a good topic for this website" + (f" within your focus ({focus.text})" if focus else "") + ". Upload data from another competitor."
    return res

def generate(site_id, weeks=4, today=None, use_llm=True, save=True):
    """Build the plan and save it. Old suggestions are replaced; anything the owner already decided is kept."""
    try: res = build(site_id, weeks, today, use_llm)
    except Exception as e:
        status_note(site_id, "failed", "plan_failed", "The content plan could not be built: " + _plain(e), "Try again in a few minutes. If it keeps happening, contact support.", "contentplan"); raise
    if not save: return res
    if res["reason"] and not res["items"]:
        if res["skipped"]:          # there was data, so the old suggestions are out of date (for example outside the new focus)
            for i in res["replaces"]: _delete("content_plan", {"id": i, "status": "suggested"})
        status_note(site_id, "waiting", "plan_empty", res["reason"], "Upload competitor data, then build the plan again." if re.search(r"(?i)upload", res["reason"]) else "", "contentplan"); return res
    try:
        for i in res["replaces"]: _delete("content_plan", {"id": i, "status": "suggested"})       # still suggested: a decision made a second ago wins
        stamp = _now(); rows = [{**i, "created_at": stamp} for i in res["items"]]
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


def pick(site_id, n):
    """Ids of the best n suggested topics, best first: what the owner chose himself, then by score. Rows that today's rules would refuse are left out."""
    if n <= 0: return []
    plan = _all("content_plan", site_id=f"eq.{site_id}"); mine = owner_chosen(plan); site = (sb.select("sites", id=f"eq.{site_id}") or [{}])[0]
    d = {"site": site, "posts": [], "gsc": []}; city = site_city(d); med = medical(site)
    def ok(r):
        if unsafe_text(r.get("title"), site.get("banned_terms") or []): return False      # approve() would refuse it as well
        why = T.reject(r.get("primary_keyword"), city) if med and r["id"] not in mine else None
        return not why or (city is None and "we do not know which city" in why)            # the city was checked when the plan was built
    rows = [r for r in plan if r.get("status") == "suggested" and ok(r)]
    rows.sort(key=lambda r: (r["id"] not in mine, -(_num(r.get("score")) or 0), str(r.get("publish_date") or ""), r["id"]))
    return [r["id"] for r in rows[:int(n)]]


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
        _r.each("all", lambda s: generate(s, a.weeks, use_llm=not a.no_ai, save=not a.preview), kinds=("wordpress", "static", "html", "cms")); return 0
    res = generate(a.site, a.weeks, use_llm=not a.no_ai, save=not a.preview)
    print(json.dumps(res, indent=2, default=str)) if a.json else show(res)
    return 0

if __name__ == "__main__": sys.exit(main())
