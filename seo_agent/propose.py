import os, json, anthropic
SYS = """You are an SEO editor for a medical/cosmetic surgery clinic website. Write ONE title and ONE meta description
for the page. Rules: title 30-60 chars; meta 110-160 chars; use only facts present in the input; NEVER claim rankings,
guarantees, percentages, 'best', FDA/NABH approvals, or competitor names. Use top_queries: the title must contain the
highest-impression query naturally, and the meta must add a concrete reason to click. Mention only things shown in h1/h2:
if the headings do not show reviews, prices or surgeon details, do not mention them. If the current title already does
this well, return it unchanged. If the current title contains a city name (Gurgaon, Delhi), keep that city in the new title.
Keep brand suffix ' | Kalosa' only if the title stays under 60.
Reply with JSON only: {"title":"","meta":"","why":""}"""
def propose(page, live, queries, feedback=""):
    cl = anthropic.Anthropic()
    msg = {"url": page, "current_title": live["title"], "current_meta": live["meta"], "h1": live["h1"],
           "h2": live.get("h2", []), "top_queries": queries, "previous_errors": feedback}
    r = cl.messages.create(model=os.environ.get("SEO_MODEL", "claude-haiku-5-5"), max_tokens=2000, system=SYS,
                           messages=[{"role": "user", "content": json.dumps(msg)}])
    t = "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
    return json.loads(t[t.index("{"): t.rindex("}") + 1])


# ---------- one open suggestion per page and kind ----------
# Every writer of the proposals table should go through add(): the same page never collects a pile of open ("pending") duplicates.
#   title_meta, alt_text           one open suggestion per page; a newer, different one replaces the older (the older is marked rejected, not deleted)
#   tech_fix                       one per page and fix type / code (same rule)
#   internal_link                  one per page and target URL
#   anything else (schema, content_add, ...)   only an exact copy is skipped
def _stable(o):
    return json.dumps(o, sort_keys=True, ensure_ascii=False, default=str)

def disc(prop):
    """The part of a proposal that, together with site, page and kind, says 'this is the same suggestion'."""
    k, n = prop.get("kind"), (prop.get("new") or {})
    if k in ("title_meta", "alt_text"): return ""
    if k == "internal_link": return str(n.get("url") or "").rstrip("/").lower()
    if k == "tech_fix": return f"{n.get('fix_type') or ''}|{n.get('code') or ''}" + (f"|{(n.get('data') or {}).get('url')}" if n.get("fix_type") == "link_add" else "")      # one page can get links to several others
    return _stable(n)

def open_duplicates(prop, store=None):
    """Open (pending) rows for the same site, page, kind and disc()."""
    store = store or _sb()
    rows = store.select("proposals", site_id=f"eq.{prop['site_id']}", page=f"eq.{prop['page']}", kind=f"eq.{prop['kind']}", status="eq.pending", order="id.asc")
    return [r for r in rows if disc(r) == disc(prop)]

def add(prop, store=None, now=None):
    """Insert a proposal unless an identical open one exists. Returns (row, action) with action in 'inserted' | 'duplicate' | 'replaced'.
    Only proposals that are waiting for a person (pending) are compared; auto-approved rows (status 'approved') are inserted as given."""
    store = store or _sb()
    if prop.get("status", "pending") != "pending": return store.insert("proposals", [prop])[0], "inserted"
    dups = open_duplicates(prop, store)
    if dups and any(_stable(d.get("new")) == _stable(prop.get("new")) for d in dups): return dups[-1], "duplicate"
    for d in dups:
        store.update("proposals", {"id": d["id"]}, {"status": "rejected", "decided_by": "auto:dedupe", "decided_at": now or _now(),
                                                   "reason": ((d.get("reason") or "") + " | Replaced by a newer suggestion for the same page.").strip(" |")[:1500]})
    return store.insert("proposals", [prop])[0], ("replaced" if dups else "inserted")

def _sb():
    from . import sb; return sb

def _now():
    import datetime as dt; return dt.datetime.now(dt.timezone.utc).isoformat()
