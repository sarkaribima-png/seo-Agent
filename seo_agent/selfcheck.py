"""Agent-side "System check" (schema_v36.sql: system_checks). The dashboard shows the newest run on its System check page.

    python -m seo_agent.selfcheck            # run every check, store the results, print a short summary

What only the agent can see (the dashboard cannot): is the Claude key present and accepted, is the password vault key valid,
are the Google Search Console credentials present, are the saved logins for each site complete.
Every result is ok / warn / fail with plain-English what / why / fix (owner-facing text never names keys, tokens or workflows;
technical hints go in `tech`, which the dashboard only offers through "Copy details for my web helper").
NEVER stores or prints a key, token or password: only whether it is present and whether it works.
Exit code is 0 even when checks fail (the results are the product); it is 1 only if the results could not be saved."""
import datetime as dt, json, os, sys
from . import sb, vault
from .failure_reasons import redact

STALE_CLAUDE_DAYS = 7
OK, WARN, FAIL = "ok", "warn", "fail"


def _row(check_id, status, title, what, why="", fix="", fix_label="", fix_href="", tech="", site_id=None):
    assert status in (OK, WARN, FAIL)
    return {"check_id": check_id, "site_id": site_id, "status": status, "title": title, "what": what, "why": why, "fix": fix,
            "fix_label": fix_label or None, "fix_href": fix_href or None, "tech": redact(tech, 300) or None}


def _env(name):
    """Same lookup as the vault: a real environment variable, else the blob the scheduled jobs pass in."""
    try: return vault._env(name)
    except Exception: return os.environ.get(name)


def _http_get(url, headers, timeout=15):
    import requests
    r = requests.get(url, headers=headers, timeout=timeout); return r.status_code


# ---------------------------------------------------------------- individual checks (each returns a list of rows, never raises)
def check_claude_key(get=_http_get):
    key = _env("ANTHROPIC_API_KEY"); title = "Writing assistant (Claude)"
    if os.environ.get("LLM_DISABLED") == "1":
        return [_row("claude_key", WARN, title, "The writing assistant is switched off on purpose.", "Posts will use the simple built-in templates instead of being written by the assistant.",
                     "Ask your web helper to switch it back on if you want fuller posts.", tech="LLM_DISABLED=1")]
    if not key:
        return [_row("claude_key", FAIL, title, "The writing assistant has no key, so it cannot write posts.", "New posts and plans that need writing will not be created.",
                     "Ask your web helper to add the Claude key once. You will not need to do it again.", "Copy details for my web helper", tech="ANTHROPIC_API_KEY is not set for the agent jobs")]
    try: code = get("https://api.anthropic.com/v1/models", {"x-api-key": key, "anthropic-version": "2023-06-01"})
    except Exception as e:
        return [_row("claude_key", WARN, title, "A key is saved, but we could not reach the writing assistant to confirm it works.", "This is usually a short internet problem. The next check will confirm.",
                     "Run the check again in a few minutes.", tech=f"{type(e).__name__}")]
    if code == 200: return [_row("claude_key", OK, title, "The writing assistant key is saved and accepted.", "Posts can be written.")]
    if code in (401, 403): return [_row("claude_key", FAIL, title, "The writing assistant key was refused. It may have expired or been removed.", "Posts cannot be written until it is replaced.",
                                       "Ask your web helper to put in a new Claude key.", tech=f"Anthropic answered {code}")]
    return [_row("claude_key", WARN, title, "A key is saved, but the writing assistant gave an unexpected answer.", "It may be a temporary problem on their side.", "Run the check again later.", tech=f"Anthropic answered {code}")]


def check_claude_recent(now=None, select=sb.select):
    title = "Writing assistant used recently"; now = now or dt.datetime.now(dt.timezone.utc)
    try: rows = select("llm_usage", select="created_at", order="created_at.desc", limit="1")
    except Exception: return [_row("claude_recent", WARN, title, "We could not read the usage record.", "It is only a signal, nothing is broken because of it.", "Ask your web helper to check the latest database update was applied.", tech="llm_usage unreadable")]
    if not rows: return [_row("claude_recent", WARN, title, "DATA NOT AVAILABLE: the writing assistant has not been used yet.", "Nothing has been written yet.", "Create a plan and approve a topic; the first post will show here.", "Open the plan", "/plan")]
    try: t = dt.datetime.fromisoformat(str(rows[0]["created_at"]).replace("Z", "+00:00"))
    except Exception: return [_row("claude_recent", WARN, title, "DATA NOT AVAILABLE: the last use time could not be read.")]
    days = (now - t).days
    if days > STALE_CLAUDE_DAYS: return [_row("claude_recent", WARN, title, f"The writing assistant was last used {days} days ago.", "If posts are expected, something may be stuck.", "Open Needs attention to see if anything failed.", "Needs attention", "/status")]
    return [_row("claude_recent", OK, title, "The writing assistant was used in the last week.", "")]


def check_vault_key():
    title = "Password storage key"
    raw = _env("SEO_VAULT_KEY")
    if not raw: return [_row("vault_key", WARN, title, "The key that unlocks saved website logins is not set for the agent.", "Logins saved in the dashboard cannot be used by the agent. Older setups that use separate saved logins still work.",
                             "Ask your web helper to add it once if you save logins in the dashboard.", "Copy details for my web helper", tech="SEO_VAULT_KEY is not set for the agent jobs")]
    try: vault.parse_key(raw)
    except Exception as e: return [_row("vault_key", FAIL, title, "The key that unlocks saved website logins is not valid.", "Saved logins cannot be read, so the agent cannot work on those websites.",
                                       "Ask your web helper to paste the original key again.", "Copy details for my web helper", tech=str(e))]
    return [_row("vault_key", OK, title, "The password storage key is set and valid.", "Saved logins can be read by the agent.")]


def check_gsc():
    title = "Google Search Console access"; raw = _env("GSC_SERVICE_ACCOUNT_JSON")
    if not raw: return [_row("gsc_access", WARN, title, "The link to Google Search Console is not set up for the agent.", "Search numbers (clicks, impressions) will show as DATA NOT AVAILABLE.",
                             "Ask your web helper to add the Google access once.", "Copy details for my web helper", tech="GSC_SERVICE_ACCOUNT_JSON is not set for the agent jobs")]
    try: ok = bool(json.loads(raw).get("client_email"))
    except Exception: ok = False
    if not ok: return [_row("gsc_access", FAIL, title, "The Google Search Console access details are saved but cannot be read.", "Search numbers will not load.", "Ask your web helper to paste the Google access file again.", "Copy details for my web helper", tech="GSC_SERVICE_ACCOUNT_JSON is not valid JSON or has no client_email")]
    return [_row("gsc_access", OK, title, "Google Search Console access is saved.", "It does not prove each site is shared with it; the Search numbers page shows that.")]


NEEDED = {"wordpress": ("wp_user", "wp_app_password"), "html": ("ftp_host", "ftp_user", "ftp_password"), "php": ("ftp_host", "ftp_user", "ftp_password")}


CMS_NEEDED = {"shopify": ("cms_key", "cms_secret"), "ghost": ("cms_key",), "webflow": ("cms_key",), "webhook": ("cms_secret",)}


def _needed(s, typ, key_of=None):
    """Which logins this website needs. Shopify needs one or two: a ready access key works alone, a Client ID needs its partner."""
    if typ != "cms": return NEEDED.get(typ) or NEEDED["html"]
    c = s.get("cms") or {}
    try: c = json.loads(c) if isinstance(c, str) else c
    except ValueError: c = {}
    need = CMS_NEEDED.get(c.get("platform"), ("cms_key",))
    if c.get("platform") == "shopify":
        from .cms import SHOPIFY_TOKEN
        if SHOPIFY_TOKEN.match((key_of or vault.from_vault)(f"{(s.get('secrets_prefix') or s['id'].upper()).upper()}_CMS_KEY") or ""): need = ("cms_key",)
    return need


def _vault_kinds(site_id, status=None):
    try: rows = (status or vault.status)(site_id)
    except Exception: return None
    return {r["kind"] for r in rows}


def check_site_logins(sites, vault_status=None, secret=None, key_of=None):
    """Per active site: are all the logins this kind of website needs saved (in the vault, or the older separate saved logins)?"""
    out = []; secret = secret or _env
    for s in sites:
        if s.get("active") is False or s.get("mode") == "paused": continue
        sid = s["id"]; dom = s.get("domain") or sid; typ = "wordpress" if s.get("type") == "wordpress" else ("html" if s.get("type") in (None, "static", "html") else s.get("type"))
        need = _needed(s, typ, key_of); title = f"Saved logins for {dom}"
        have = _vault_kinds(sid, vault_status)
        if have is None:
            out.append(_row("site_logins", WARN, title, "We could not read which logins are saved.", "The agent may not be able to work on this site.", "Ask your web helper to check the latest database update was applied.", site_id=sid, tech="site_credentials unreadable")); continue
        prefix = (s.get("secrets_prefix") or sid.upper()).upper()
        legacy = {k for k in need if secret(f"{prefix}_{k.upper()}")}
        missing = [k for k in need if k not in have and k not in legacy]
        if not missing: out.append(_row("site_logins", OK, title, "All the logins the agent needs for this website are saved.", site_id=sid)); continue
        out.append(_row("site_logins", FAIL, title, "Some logins for this website are missing.", "The agent cannot publish or fix anything on this website until they are added.",
                        "Open Sites and enter the website logins, then press Test connection.", "Open Sites", "/sites", f"missing: {', '.join(missing)}", site_id=sid))
    return out


def check_database(select=sb.select):
    try: select("sites", select="id", limit="1"); return [_row("database", OK, "Database", "The agent can read and save to the database.", "Everything the agent learns is stored.")]
    except Exception as e: return [_row("database", FAIL, "Database", "The agent could not read the database.", "Nothing can be saved or planned.", "Ask your web helper to check the database key.", "Copy details for my web helper", tech=type(e).__name__)]


# ---------------------------------------------------------------- run
def run_all(get=_http_get, select=sb.select, vault_status=None, now=None):
    rows = []
    for f in (lambda: check_database(select), lambda: check_claude_key(get), lambda: check_claude_recent(now, select), check_vault_key, check_gsc):
        try: rows += f()
        except Exception as e: rows.append(_row("selfcheck_internal", WARN, "System check", "One check could not run.", "", "Run the check again.", tech=type(e).__name__))
    try: sites = select("sites", select="id,domain,type,mode,active,secrets_prefix,cms")
    except Exception:
        try: sites = select("sites", select="id,domain,type,mode,active,secrets_prefix")      # the database update for hosted platforms is not there yet
        except Exception: sites = []
    rows += check_site_logins(sites, vault_status)
    return rows


def save(rows, run_id=None, insert=sb.insert):
    run_id = run_id or dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    insert("system_checks", [{**r, "run_id": run_id} for r in rows]); return run_id


def main(argv=None):
    rows = run_all()
    for r in rows: print(f"[{r['status'].upper():4}] {r['title']}" + (f" ({r['site_id']})" if r["site_id"] else "") + f": {r['what']}")
    try: rid = save(rows)
    except Exception as e: print("results could not be saved:", redact(e)); return 1
    print("saved run", rid, "-", sum(r["status"] == FAIL for r in rows), "fail,", sum(r["status"] == WARN for r in rows), "warn"); return 0


if __name__ == "__main__": sys.exit(main(sys.argv[1:]))
