import os, re, html, json, requests
_warned = set()
def _from_json(name):
    try: return (json.loads(os.environ.get("SECRETS_JSON") or "{}")).get(name) or None
    except (ValueError, AttributeError): return None
def _from_vault(name):
    try:
        from .vault import from_vault   # the encrypted vault (saved from the dashboard). Needs SEO_VAULT_KEY; returns None if absent or unreadable.
        return from_vault(name)
    except Exception: return None
def secret(name):
    """A login by name (PREFIX_WP_USER / PREFIX_WP_APP_PASSWORD / PREFIX_FTP_*). Works for any site added later.
    Order: 1) the vault (what the owner saved in the dashboard, the newest source), 2) the environment, 3) SECRETS_JSON (GitHub secrets).
    The vault wins so that a login changed in the dashboard is really used; an old GitHub secret with the same name can no longer
    silently override it. If a vault value is missing or unreadable the older sources still work, so nothing gets worse.
    Emergency switch: SEO_SECRETS_PREFER=env restores the old order. A note (name only, never a value) is printed when both exist and differ."""
    old = os.environ.get(name) or _from_json(name)
    if (os.environ.get("SEO_SECRETS_PREFER") or "").strip().lower() == "env":
        return old or _from_vault(name)
    v = _from_vault(name)
    if v:
        if old and old != v and name not in _warned:
            _warned.add(name); print(f"note: {name}: using the login saved in the dashboard; an older GitHub secret with the same name is ignored (you can delete it)")
        return v
    return old
ADDRESS_CHANGED = "The address was changed. Save the key again under Connections."
def secret_for(name, address):
    """secret(), for a key that is sent to an address people can change in a browser (sites.cms, site_settings_owner.tools). A key saved in the dashboard belongs to the address it was
    tested with: any other address gets nothing. Keys from the environment or SECRETS_JSON were put there by the web helper and are not checked."""
    v = secret(name)
    if not v or _from_vault(name) != v: return v
    if (os.environ.get("SEO_SECRETS_PREFER") or "").strip().lower() == "env" and (os.environ.get(name) or _from_json(name)): return v      # taken from the environment
    from .vault import tested_address
    if not address or tested_address(name) != address: raise RuntimeError(ADDRESS_CHANGED)
    return v
class WP:
    def __init__(self, site):
        p = site.get("secrets_prefix") or site["id"].upper(); self.base = site["wp_base"].rstrip("/")
        u, pw = secret(f"{p}_WP_USER"), secret(f"{p}_WP_APP_PASSWORD")
        if not (u and pw): raise RuntimeError(f"Add the GitHub secrets {p}_WP_USER and {p}_WP_APP_PASSWORD for this site")
        self.auth = (u, pw)
        self.api = self.base + "/wp-json/seo-agent/v1"
    def _req(self, m, path, **kw):
        r = requests.request(m, self.api + path, auth=self.auth, timeout=60, **kw)
        if not r.ok: raise RuntimeError(f"WordPress {r.status_code} on {path}: {r.text[:200]}")
        return r.json()
    def live(self, url):
        h = requests.get(url, params={"nc": os.urandom(3).hex()}, timeout=30).text
        g = lambda rx: (re.search(rx, h, re.S | re.I) or [None, ""])[1].strip()
        clean = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
        h2 = [clean(x) for x in re.findall(r"<h2[^>]*>(.*?)</h2>", h, re.S | re.I)]
        return {"title": html.unescape(g(r"<title>(.*?)</title>")),
                "meta": html.unescape(g(r'<meta name="description" content="(.*?)"')),
                "h1": clean(g(r"<h1[^>]*>(.*?)</h1>")), "h2": [x for x in h2 if x][:25],
                "post_id": g(r"page-id-(\d+)") or g(r"postid-(\d+)")}
    def audit(self, post_id): return self._req("GET", f"/audit/{int(post_id)}")
    def set_seo(self, post_id, title, meta):
        return self._req("POST", f"/seo/{int(post_id)}", json={"title": title, "description": meta})
    def rollback(self, post_id, backup_id):
        return self._req("POST", f"/rollback/{int(post_id)}", json={"backup_id": int(backup_id)})
    def add_mod(self, post_id, kind, data):
        return self._req("POST", f"/mod/{int(post_id)}", json={"kind": kind, **data})
    def rollback_mod(self, post_id, mod_id):
        return self._req("POST", f"/mod-rollback/{int(post_id)}", json={"mod_id": int(mod_id)})
    def caps(self):
        """What the installed helper plugin can do ({} when it is missing or old)."""
        if not hasattr(self, "_caps"):
            try: self._caps = self._req("GET", "/ping")
            except Exception: self._caps = {}
        return self._caps
    def tech_types(self): return set(self.caps().get("tech") or [])
    def redirects_ok(self): return self.caps().get("redirects") is True      # needs plugin 0.5.0 and a login that may change site settings
    def add_redirect(self, data): return self._req("POST", "/redirects", json=data)
    def remove_redirect(self, rid): return self._req("POST", "/redirects-rollback", json={"id": int(rid)})
    def page_text(self, url):
        h = requests.get(url, params={"nc": os.urandom(3).hex()}, timeout=30, headers={"User-Agent": "Mozilla/5.0"}).text
        h = re.sub(r"(?is)<(script|style|noscript|nav|header|footer)[^>]*>.*?</\1>", " ", h)
        return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h)))
    def mod_visible(self, url, mod_id, tries=4):
        import time
        for i in range(tries):
            try:
                if f'data-sab="{int(mod_id)}"' in requests.get(url, params={"nc": os.urandom(3).hex()}, timeout=30, headers={"User-Agent": "Mozilla/5.0"}).text: return True
            except requests.RequestException: pass
            time.sleep(5)
        return False
    def all_ids(self):
        ids = []
        for kind in ("pages", "posts"):
            n = 1
            while True:
                r = requests.get(f"{self.base}/wp-json/wp/v2/{kind}", auth=self.auth, timeout=60,
                                 params={"per_page": 100, "page": n, "status": "publish", "_fields": "id"})
                if r.status_code != 200 or not r.json(): break
                ids += [x["id"] for x in r.json()]; n += 1
        return ids



def client(site):
    if site.get("type") in ("static", "html"):
        from .static import Static
        return Static(site)
    if site.get("type") == "cms":      # Shopify, Ghost, Webflow, webhook
        from .cms import CMS
        return CMS(site)
    return WP(site)
