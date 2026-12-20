"""Fix site addresses: find pages of a plain HTML site that still say their address is another website (an old or wrong domain listed in sites.host_aliases)
and suggest the correction page by page. Nothing goes live until the owner approves each suggestion.
Looks at: the page address (canonical), og:url / twitter:url, other-language links (hreflang), structured data (JSON-LD), and sitemap.xml (the <loc> lines).
Suggestions are stored in the proposals table as kind 'tech_fix' (source 'site_addresses', never auto-approved). Applying them uses the site's normal backup,
and rollback_mod / technical_fixer.apply_rollbacks undo them (the same revert file the other website fixes write).
Run: python -m seo_agent.site_addresses <site_id|all> [--dry]      env: ADDR_VERIFY_TRIES (3), ADDR_VERIFY_WAIT (5 s), ADDR_MAX_PAGES (200)"""
import os, re, sys, json, time, html, posixpath, datetime as dt
from urllib.parse import urlparse
import requests
from . import sb, propose
from .static import (CANON_TAG, HREFLANG_TAG, LDJSON_TAG, _meta_rx, _attr, bare_host, host_of, swap_host, Static)

AGENT = "site_addresses"
FIX_TYPE, CODE = "address_fix", "foreign_host_url"
UA = {"User-Agent": "Mozilla/5.0 (compatible; SEOAgentSiteAddresses/1.0)"}
LOC = re.compile(r"<loc>(\s*)(.*?)(\s*)</loc>", re.S | re.I)
now = lambda: dt.datetime.now(dt.timezone.utc).isoformat()


def alias_set(site):
    """Hosts that are NOT this site: sites.host_aliases (comma or space list) minus the real domain."""
    own = bare_host(site.get("domain") or "")
    return {bare_host(a) for a in re.split(r"[,\s]+", site.get("host_aliases") or "") if a.strip()} - {own, ""}

def own_base(site):
    d = re.sub(r"^https?://", "", (site.get("domain") or "").strip().lower()).split("/")[0]
    if not d: raise RuntimeError("This site has no domain saved, so the right address is not known.")
    return "https://" + d

def _fix_url(u, foreign, base):
    """Same path on the real domain when u is on a foreign host, else None."""
    u = html.unescape(u or "")
    if not re.match(r"(?i)https?://", u) or host_of(u) not in foreign: return None
    p = urlparse(u); return base.rstrip("/") + (p.path or "/") + (("?" + p.query) if p.query else "") + (("#" + p.fragment) if p.fragment else "")


# ---------- pure: one page ----------
def fix_page(h, foreign, base):
    """-> (new_html, changes). changes = [{where, from, to, old_tag, new_tag}]. Only address tags are touched; page text is never changed."""
    changes, pairs = [], {}
    def tag_edit(m, where, attr):
        tag = m.group(0); v = _attr(tag, attr); nv = _fix_url(v, foreign, base)
        if not nv: return tag
        new = re.sub(r'(\b%s=)(["\']).*?\2' % attr, lambda x: f'{x.group(1)}"{html.escape(nv, quote=True)}"', tag, count=1, flags=re.I | re.S)
        changes.append({"where": where, "from": html.unescape(v), "to": nv, "old_tag": tag, "new_tag": new}); pairs[tag] = new; return new
    h = CANON_TAG.sub(lambda m: tag_edit(m, "page address (canonical)", "href"), h)
    h = HREFLANG_TAG.sub(lambda m: tag_edit(m, "other-language link", "href"), h)
    for nm, where in (("og:url", "og:url"),):
        h = _meta_rx("property", nm).sub(lambda m: tag_edit(m, where, "content"), h)
    h = _meta_rx("name", "twitter:url").sub(lambda m: tag_edit(m, "twitter:url", "content"), h)
    def ld(m):
        blk = m.group(0); new = swap_host(blk, foreign, base)
        if new == blk: return blk
        urls = sorted({x for x in re.findall(r"https?://[^\s\"'<>\\]+", blk) if host_of(x) in foreign})
        for u in urls: changes.append({"where": "structured data (JSON-LD)", "from": u, "to": _fix_url(u, foreign, base) or u, "old_tag": None, "new_tag": None})
        changes.append({"where": "_ld_block", "from": "", "to": "", "old_tag": blk, "new_tag": new}); return new
    h = LDJSON_TAG.sub(ld, h)
    return h, changes

def fix_sitemap(xml, foreign, base):
    """-> (new_xml, changes, skipped). An entry whose corrected address is already listed is left alone (listed in skipped) so the change can be undone exactly."""
    have = {html.unescape(m.group(2)).strip().rstrip("/").lower() for m in LOC.finditer(xml)}; changes, skipped = [], []
    def f(m):
        old = html.unescape(m.group(2)).strip(); nv = _fix_url(old, foreign, base)
        if not nv: return m.group(0)
        if nv.rstrip("/").lower() in have: skipped.append(old); return m.group(0)
        new = f"<loc>{m.group(1)}{html.escape(nv, quote=False)}{m.group(3)}</loc>"
        changes.append({"where": "sitemap entry", "from": old, "to": nv, "old_tag": m.group(0), "new_tag": new}); have.add(nv.rstrip("/").lower()); return new
    return LOC.sub(f, xml), changes, skipped

def pairs_of(changes):
    seen, out = set(), []
    for c in changes:
        if c.get("old_tag") and c["old_tag"] not in seen: seen.add(c["old_tag"]); out.append({"old": c["old_tag"], "new": c["new_tag"]})
    return out

def summarize(changes):
    shown = [c for c in changes if c["where"] != "_ld_block"]
    return "; ".join(f"{c['where']}: {c['from']} -> {c['to']}" for c in shown[:6]) + (f"; and {len(shown) - 6} more" if len(shown) > 6 else "")


# ---------- proposals ----------
def plain_reason(url, changes, domain, foreign, skipped=()):
    n = len([c for c in changes if c["where"] != "_ld_block"]); h = ", ".join(sorted(foreign))
    t = (f"This page still gives its address as {h}, which is not your website. Search engines may read that as 'this page lives somewhere else'. "
         f"The suggestion moves {n} address{'es' if n != 1 else ''} on this page to {domain}. No visible text changes. You can undo it afterwards.")
    if skipped: t += f" {len(skipped)} sitemap line(s) were left as they are because the correct address is already listed."
    return t

def proposal_row(site_id, url, post_id, changes, domain, foreign, skipped=()):
    pairs = pairs_of(changes); shown = [{k: c[k] for k in ("where", "from", "to")} for c in changes if c["where"] != "_ld_block"]
    return {"site_id": site_id, "page": url, "post_id": post_id, "kind": "tech_fix", "needs_approval": True, "status": "pending", "source": "site_addresses",
            "reason": plain_reason(url, changes, domain, foreign, skipped), "old": {"before": summarize(changes)},
            "new": {"fix_type": FIX_TYPE, "code": CODE, "target_url": url, "risk": "RISKY", "before": ", ".join(sorted({c["from"] for c in shown}))[:1000],
                    "after": ", ".join(sorted({c["to"] for c in shown}))[:1000], "changes": shown[:100], "pairs": pairs}}

def page_urls(w, limit, base=None):
    """Page URLs of the site, always written on the real domain (the file is found by its path, so the host part does not matter)."""
    out = []
    try: out += [w.urls[p] for p in w.all_ids() if p in w.urls]
    except Exception: pass
    try: out += w._walk()
    except Exception: pass
    if base: out = [base.rstrip("/") + (urlparse(u).path or "/") + (("?" + urlparse(u).query) if urlparse(u).query else "") for u in out]
    seen = []; [seen.append(u) for u in out if u not in seen]
    return seen[:limit]

def sitemap_files(w, base, foreign):
    """sitemap.xml and the sitemap files it lists (one level), as [(url, text)] read from the server's own files."""
    out = []; root = base.rstrip("/") + "/sitemap.xml"
    try: pid = w._reg(root); u, f, h, enc = w._load(pid)
    except Exception: return out
    out.append((root, h))
    for loc in [html.unescape(m.group(2)).strip() for m in LOC.finditer(h)]:
        if loc.lower().endswith(".xml") and host_of(loc) in (foreign | {host_of(base)}):
            u2 = base.rstrip("/") + urlparse(loc).path
            try: p2 = w._reg(u2); _, _, h2, _ = w._load(p2); out.append((u2, h2))
            except Exception: pass
    return out

def scan(site, w, limit=None):
    """-> [(url, post_id, changes, skipped)] for every file that mentions a foreign host in the places listed at the top. Reads the server's files; changes nothing."""
    foreign = alias_set(site); base = own_base(site); res = []
    if not foreign: return res
    limit = limit or int(os.environ.get("ADDR_MAX_PAGES") or 200)
    for url in page_urls(w, limit, base):
        if url.lower().endswith(".xml"): continue
        try: pid = w._reg(url); _, _, h, _ = w._load(pid)
        except Exception: continue
        _, ch = fix_page(h, foreign, base)
        if ch: res.append((url, pid, ch, []))
    for url, text in sitemap_files(w, base, foreign):
        _, ch, sk = fix_sitemap(text, foreign, base)
        if ch: res.append((url, w.pid(url), ch, sk))
    return res

def already_open(site_id, url):
    """True when this page already has an approved suggestion (about to be applied)."""
    return bool(sb.select("proposals", site_id=f"eq.{site_id}", page=f"eq.{url}", kind="eq.tech_fix", source="eq.site_addresses", status="in.(approved)", select="id", limit="1"))

def failed_twice(site_id, url):
    return len(sb.select("proposals", site_id=f"eq.{site_id}", page=f"eq.{url}", kind="eq.tech_fix", source="eq.site_addresses", status="eq.failed", select="id")) >= 2

def suggest(site_id, site, w, dry=False):
    """Create one pending suggestion per affected page (duplicates are skipped through propose.add). Returns counts."""
    found = scan(site, w); foreign = alias_set(site); base = own_base(site); domain = urlparse(base).netloc; n = {"pages": len(found), "added": 0, "duplicate": 0, "replaced": 0, "skipped": 0}
    for url, pid, ch, sk in found:
        if dry: print(f"would suggest: {url}: {summarize(ch)}"); continue
        if already_open(site_id, url) or failed_twice(site_id, url): n["skipped"] += 1; continue
        _, act = propose.add(proposal_row(site_id, url, pid, ch, domain, foreign, sk))
        n["added" if act == "inserted" else act] += 1
    return n


# ---------- apply (only approved suggestions of this tool) ----------
def live_clean(url, foreign, fetcher=None):
    """True when the freshly fetched file no longer names a foreign host in an address place."""
    r = (fetcher or (lambda u: requests.get(u, params={"nc": os.urandom(3).hex()}, headers=UA, timeout=25)))(url)
    if getattr(r, "status_code", 200) != 200: return False
    t = r.text
    if url.lower().endswith(".xml"): return not any(host_of(html.unescape(m.group(2)).strip()) in foreign for m in LOC.finditer(t))
    _, ch = fix_page(t, foreign, "https://x.invalid"); return not ch

def apply_one(site, w, p, fetcher=None, sleep=time.sleep):
    """Apply one approved suggestion. Returns (ok, backup_id | plain reason). Re-checks the file first and only swaps the exact tags that were approved."""
    if p.get("source") != "site_addresses" or (p.get("new") or {}).get("fix_type") != FIX_TYPE: raise RuntimeError("not an address fix")
    if p.get("status") != "approved" or str(p.get("decided_by") or "").startswith("auto:"): raise RuntimeError("An address change is only applied after the owner approves it.")
    url = p["page"]; foreign = alias_set(site); pid = w._reg(url); _, f, h, enc = w._load(pid)
    pairs = [x for x in (p["new"].get("pairs") or []) if x["old"] in h]
    if not pairs: return False, "The addresses on this page have already changed (or the page was edited), so nothing was changed. Run the address check again."
    new = h
    for x in pairs: new = new.replace(x["old"], x["new"])
    mid = int(time.time() * 1000); w._save(f, new, enc, h.encode(enc, "replace"), mid)
    w._rem().write(posixpath.join(w.root, ".sab", f"{mid}.alt.json"), json.dumps(pairs).encode())
    tries = int(os.environ.get("ADDR_VERIFY_TRIES") or 3); wait = float(os.environ.get("ADDR_VERIFY_WAIT") or 5)
    for k in range(tries):
        try:
            if live_clean(url, foreign, fetcher): return True, mid
        except requests.RequestException: pass
        if k < tries - 1: sleep(wait)
    try: w.rollback_mod(pid, mid)
    except Exception as e: return False, f"The change was saved but could not be confirmed on the live page, and it could not be undone: {str(e)[:100]}"
    return False, "The change was saved but did not show on the live page (page cache?), so it was undone."

def apply_approved(site_id, site, w, fetcher=None, sleep=time.sleep):
    n = 0
    for p in sb.select("proposals", site_id=f"eq.{site_id}", status="eq.approved", kind="eq.tech_fix", source="eq.site_addresses"):
        try:
            ok, m = apply_one(site, w, p, fetcher, sleep)
            if ok: sb.update("proposals", {"id": p["id"]}, {"status": "applied", "applied_at": now(), "backup_id": m}); n += 1; print("address fixed:", p["page"])
            else: sb.update("proposals", {"id": p["id"]}, {"status": "failed", "reason": str(m)[:300]}); print("FAILED", p["id"], m)
        except Exception as e: sb.update("proposals", {"id": p["id"]}, {"status": "failed", "reason": str(e)[:300]}); print("FAILED", p["id"], e)
    return n

def run_site(site_id, dry=False, client=None, fetcher=None, sleep=time.sleep):
    from . import run as R
    cfg = R.sites()[site_id]; row = (sb.select("sites", id=f"eq.{site_id}") or [{}])[0]; site = {**cfg, **{k: v for k, v in row.items() if v not in (None, [], "")}}; site["id"] = site_id
    if site.get("mode") == "paused": return print("site paused from dashboard")
    w = client
    if w is None:
        from . import wp; w = wp.client(site)
    if not getattr(w, "static", False): return print("not a plain HTML site: nothing to do")
    if not alias_set(site): return print("no other site addresses are listed for this site (host_aliases): nothing to check")
    if not dry: apply_approved(site_id, site, w, fetcher, sleep)
    r = suggest(site_id, site, w, dry); print(f"{site_id}: pages with a wrong address: {r['pages']} | new suggestions: {r['added']} | replaced: {r['replaced']} | already waiting: {r['duplicate']} | skipped: {r['skipped']}")

if __name__ == "__main__":
    a = sys.argv[1:]
    if not a: raise SystemExit("usage: python -m seo_agent.site_addresses <site_id|all> [--dry]")
    from . import run as _r
    _r.each(a[0], lambda sid: run_site(sid, "--dry" in a), kinds=("static", "html"))
