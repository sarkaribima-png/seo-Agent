"""Publishing to hosted platforms through their official interfaces. Same small interface as static.Static, so the writer, the gates, the daily limit and the approval work unchanged:
  upload_image(bytes, name) -> url | publish_post(post) -> (live url, notes) | first_published(post) -> 'YYYY-MM-DD' or None | static = True (no draft is kept on the platform)
sites.type = 'cms', sites.cms = {"platform": "shopify|ghost|webflow|webhook", ...}. Keys come from the vault: PREFIX_CMS_KEY and PREFIX_CMS_SECRET.
One article per post, always: the platform's own id is remembered in content_posts.remote_id and used for updates. When that id was never saved (the run died, the database
was away), publish_post first LOOKS on the platform for an article of this very post and updates it. An article of the owner that happens to have the same address is never touched:
  Shopify  our post number is a field of the article (metafield seo_agent.post_id)   Ghost  a note in the page head   Webflow  same address, made after our draft, same title
Checked against shopify.dev (2026-10), docs.ghost.org and developers.webflow.com (v2) in December 2026."""
import base64, hashlib, hmac, html, json, os, re, time
from urllib.parse import urlparse
import requests
from .humanize import plain
from .wp import secret_for

SHOPIFY_VERSION = os.environ.get("SHOPIFY_API_VERSION", "2026-10")
SHOPIFY_TOKEN = re.compile(r"shp(at|ca|ua|pa)_")      # a ready access token; shpss_ is an app's client secret
PLATFORMS = ("shopify", "ghost", "webflow", "webhook")
TITLE_FIELDS = ("meta-title", "seo-title"); TEXT_FIELDS = ("meta-description", "seo-description", "post-summary", "summary", "excerpt")
WRITE_SCOPES = {"write_content", "write_online_store_pages"}


class CMSError(RuntimeError):
    def __init__(self, text, status=None): super().__init__(text); self.status = status


def b64(b): return base64.urlsafe_b64encode(b).rstrip(b"=").decode()
def ghost_token(key, now=None):
    if not re.fullmatch(r"[0-9a-fA-F]+:(?:[0-9a-fA-F]{2})+", key or ""): raise CMSError("Ghost refused the key: this is not an Admin key (it looks like letters:letters)")
    kid, sec = key.split(":", 1); now = int(now or time.time())
    head = b64(json.dumps({"alg": "HS256", "typ": "JWT", "kid": kid}).encode()) + "." + b64(json.dumps({"iat": now, "exp": now + 300, "aud": "/admin/"}).encode())
    return head + "." + b64(hmac.new(bytes.fromhex(sec), head.encode(), hashlib.sha256).digest())


class CMS:
    static = True; cms = True
    def __init__(self, site, key=None, sec=None):
        c = site.get("cms") or {}; c = json.loads(c) if isinstance(c, str) else c
        self.site, self.c, self.platform = site, c, c.get("platform"); p = site.get("secrets_prefix") or site["id"].upper(); self.base = "https://" + re.sub(r"^https?://", "", str(site.get("domain") or "")).strip("/")
        if self.platform not in PLATFORMS: raise CMSError("Choose the platform of this website under Connections")
        self.name = self.platform.title(); self._tok = None
        self.key, self.sec = (str(v).strip() if v else None for v in ((key, sec) if key is not None or sec is not None else (secret_for(f"{p}_CMS_KEY", self.address()), secret_for(f"{p}_CMS_SECRET", self.address()))))
        need_sec = self.platform == "webhook" or (self.platform == "shopify" and not SHOPIFY_TOKEN.match(self.key or ""))
        if (not self.key and self.platform != "webhook") or (need_sec and not self.sec): raise CMSError(f"The {self.name} key of this website is missing. Add it under Connections")

    def address(self):
        """Where the keys are sent, written like cmsAddress() in dash/lib/cmscheck.ts: a key saved in the dashboard only works for this very address."""
        if self.platform == "shopify": return self._shop()
        if self.platform == "webflow": return "api.webflow.com"
        return str((self.c.get("host") or self.site.get("domain") if self.platform == "ghost" else self.c.get("url")) or "")

    def _call(self, method, url, **kw):
        from .extras import public_host
        u = urlparse(url)
        if u.scheme != "https" or not public_host(u.hostname or ""): raise CMSError(f"The {self.name} address must be a public https address")
        try: r = requests.request(method, url, timeout=60, allow_redirects=False, **kw)
        except requests.RequestException as e: raise CMSError(f"{self.name} did not answer ({type(e).__name__})") from None      # the original text holds the full address, which can be private (webhooks)
        s = r.status_code; text = plain(r.text or "")[:200]
        if "app_not_installed" in (r.text or ""): raise CMSError("Shopify gave no access: app_not_installed. The app must be installed in the shop", s)
        if "shop_not_permitted" in (r.text or ""): raise CMSError("Shopify gave no access: shop_not_permitted. The app and the shop must belong to the same Shopify organisation", s)
        if s == 401 or (s == 403 and self.platform != "webflow"): raise CMSError(f"{self.name} refused the key (code {s}). Check it under Connections", s)
        if s == 403: raise CMSError(f"{self.name} refused the key (code {s}): it needs permission to read and write the CMS", s)
        if 300 <= s < 400: raise CMSError(f"The {self.name} address sends visitors to another address. Use the final address under Connections", s)
        if s == 429: raise CMSError(f"{self.name} is busy (code 429)", s)
        if not r.ok: raise CMSError(f"{self.name} answered with an error (code {s}): {text}", s)
        try: return r.json()
        except ValueError: return {}

    # ---- pictures
    def upload_image(self, data, name):
        kind = "image/webp" if name.endswith("webp") else "image/png" if name.endswith("png") else "image/jpeg"
        if self.platform == "ghost":
            r = self._call("POST", self._ghost("images/upload/"), headers=self._gh(), files={"file": (name, data, kind)}, data={"purpose": "image", "ref": name})
            return r["images"][0]["url"]
        root = os.environ["SUPABASE_URL"].rstrip("/") + "/storage/v1/object"; k = os.environ["SUPABASE_SERVICE_KEY"]      # the other platforms load pictures by address
        path = f"post-images/{self.site['id']}/{re.sub(r'[^A-Za-z0-9._-]', '-', name)}"
        r = requests.post(f"{root}/{path}", data=data, timeout=120, headers={"apikey": k, "Authorization": f"Bearer {k}", "x-upsert": "true", "Content-Type": kind})
        if not r.ok: raise RuntimeError(f"the picture store answered {r.status_code}: {r.text[:120]}")
        return f"{root}/public/{path}"

    def first_published(self, p): return None
    def modified(self, page): return None
    def publish_post(self, p):
        rid, url = getattr(self, "_" + self.platform + "_post")(p); notes = []
        if rid:
            from . import sb
            p["remote_id"] = str(rid)      # content.publish_one saves it once more together with the new status
            try: sb.update("content_posts", {"id": p["id"]}, {"remote_id": str(rid)})
            except Exception as e: print("the platform's post number was not saved (the next publish looks it up):", str(e)[:80])
        return url, notes

    def _mark(self, p): return f"{self.site['id']}-post-{p['id']}"
    def _slugs(self, p):
        """Addresses this post may have on the platform: the live one, the wanted one, and the one used when that was taken by another article."""
        live = urlparse(p.get("publish_url") or "").path.strip("/").split("/")[-1]
        return list(dict.fromkeys(s for s in (live, p["slug"], f"{p['slug']}-{p['id']}") if s))
    def _place(self, p, find):
        """Look for this post on the platform. find(slug) -> None (address is free) | (id, ours). -> (id of our article or None, a free address for a new one)."""
        free = None
        for s in self._slugs(p):
            hit = find(s)
            if hit and hit[1]: return hit[0], s
            if not hit and not free: free = s
        if not free: raise CMSError(f"{self.name}: the address /{p['slug']} is already used by another article there")
        return None, free

    # ---- Ghost
    def _ghost(self, path): return "https://" + self.address().replace("https://", "").replace("http://", "").strip("/").removesuffix("/ghost") + "/ghost/api/admin/" + path
    def _gh(self): return {"Authorization": "Ghost " + ghost_token(self.key), "Accept-Version": "v5.0"}
    def _ghost_get(self, path):
        try: return self._call("GET", self._ghost(path), headers=self._gh())["posts"][0]
        except CMSError as e:
            if e.status == 404: return None
            raise
        except (KeyError, IndexError, TypeError): raise CMSError("Ghost gave an answer we cannot read. Check the address under Connections") from None
    def _ghost_post(self, p):
        note = f"<!-- ref: {self._mark(p)} -->"; b = {"title": p["title"], "html": p["html"], "status": "published", "meta_title": (p.get("meta_title") or "")[:300], "meta_description": (p.get("meta_description") or "")[:500], "custom_excerpt": (p.get("meta_description") or "")[:300]}
        rid = str(p.get("remote_id") or ""); old = self._ghost_get(f"posts/{rid}/") if re.fullmatch(r"[0-9a-f]{24}", rid) else None
        if not old:
            box = {}
            def find(s):
                x = box[s] = self._ghost_get(f"posts/slug/{s}/"); return x and (x["id"], note in (x.get("codeinjection_head") or ""))
            rid, slug = self._place(p, find); old = box.get(slug) if rid else None
        if old:      # our note is added to whatever the owner has in the page head; address, picture and tags stay as they are
            head = old.get("codeinjection_head") or ""; b["codeinjection_head"] = head if note in head else (head + "\n" + note).strip()
            r = self._call("PUT", self._ghost(f"posts/{old['id']}/?source=html"), headers=self._gh(), json={"posts": [{**b, "updated_at": old["updated_at"]}]})
        else:
            b.update(slug=slug, codeinjection_head=note)
            if p.get("images"): b.update(feature_image=p["images"][0]["url"], feature_image_alt=(p["images"][0].get("alt") or p["title"])[:125])
            r = self._call("POST", self._ghost("posts/?source=html"), headers=self._gh(), json={"posts": [b]})
        try: x = r["posts"][0]; return x["id"], x["url"]
        except (KeyError, IndexError, TypeError): raise CMSError("Ghost gave an answer we cannot read. Check the address under Connections") from None

    # ---- Webflow
    API = "https://api.webflow.com/v2"
    def _wf(self, method, path, **kw): return self._call(method, f"{self.API}/collections/{path}", headers={"Authorization": f"Bearer {self.key}"}, **kw)
    def _collection(self):
        cid = str(self.c.get("collection_id") or "").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{24}", cid): raise CMSError("The Webflow collection id is missing or wrong. Add it under Connections")
        try: col = self._wf("GET", cid)
        except CMSError as e:
            if e.status == 404: raise CMSError("The Webflow collection was not found. Check its id under Connections", 404) from None
            raise
        f = {x["slug"]: x for x in col.get("fields") or [] if x.get("slug")}; rich = [s for s, x in f.items() if x.get("type") == "RichText"]; body = self.c.get("body_field")
        if body and body not in rich: raise CMSError(f"The Webflow collection has no rich text field named {body}")
        body = body or (rich[0] if rich else None)      # the first one, as the Connections page shows it
        if not body: raise CMSError("The Webflow collection has no rich text field for the article")
        return cid, col, f, body
    def _webflow_data(self, p, f, body):
        d = {"name": p["title"], "slug": p["slug"], body: p["html"]}
        for want, val in ((TITLE_FIELDS, p.get("meta_title")), (TEXT_FIELDS, p.get("meta_description"))):
            for s in want:
                if s in f and f[s].get("type") == "PlainText" and val: d[s] = val
        pic = next((s for s, x in f.items() if x.get("type") == "Image"), None)
        if pic and p.get("images"): d[pic] = {"url": p["images"][0]["url"], "alt": p["images"][0].get("alt") or p["title"]}
        need = [x.get("displayName") or s for s, x in f.items() if x.get("isRequired") and s not in d]
        if need: raise CMSError("Webflow needs a value for: " + ", ".join(need[:4]) + ". Make these fields optional in Webflow")
        return d, pic
    def _webflow_post(self, p):
        cid, col, f, body = self._collection(); d, pic = self._webflow_data(p, f, body); rid = str(p.get("remote_id") or "")
        def find(s):
            x = next((i for i in self._wf("GET", f"{cid}/items", params={"slug": s, "limit": 100}).get("items") or [] if (i.get("fieldData") or {}).get("slug") == s), None)
            if not x: return None
            made, ours = str(x.get("createdOn") or "")[:19], str(p.get("created_at") or "")[:19].replace(" ", "T")
            return x["id"], bool(made and ours and made >= ours and (p.get("edited_at") or x["fieldData"].get("name") == p["title"]))
        r = None; upd = {k: v for k, v in d.items() if k not in ("slug", pic)}      # an update leaves the address and the picture alone
        if re.fullmatch(r"[0-9a-fA-F]{24}", rid):
            try: r = self._webflow_update(cid, rid, upd)
            except CMSError as e:
                if e.status != 404: raise
        if r is None:
            rid, slug = self._place(p, find)
            r = self._webflow_update(cid, rid, upd) if rid else self._wf("POST", f"{cid}/items/live", json={"fieldData": {**d, "slug": slug}}); d["slug"] = slug
        rid = r.get("id") or rid
        if not rid: raise CMSError("Webflow gave an answer we cannot read")
        return rid, f"{self.base}/{col.get('slug')}/{(r.get('fieldData') or {}).get('slug') or d['slug']}"
    def _webflow_update(self, cid, rid, data):
        try: return self._wf("PATCH", f"{cid}/items/{rid}/live", json={"fieldData": data})
        except CMSError as e:
            if e.status != 409: raise
        r = self._wf("PATCH", f"{cid}/items/{rid}", json={"fieldData": data}); x = self._wf("POST", f"{cid}/items/publish", json={"itemIds": [rid]})      # the item exists but is not live
        if rid not in (x.get("publishedItemIds") or []): raise CMSError("Webflow answered with an error: the item could not be published. " + str((x.get("errors") or [""])[0])[:120])
        return r

    # ---- Shopify
    def _shop(self):
        s = str(self.c.get("shop") or "").strip().lower().replace("https://", "").strip("/")
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.myshopify\.com", s): raise CMSError("The Shopify address must look like yourshop.myshopify.com")
        return s
    def _gql(self, q, v):
        if not self._tok and SHOPIFY_TOKEN.match(self.key): self._tok = self.key      # a permanent key of the shop's own app
        if not self._tok:      # Client ID + Client secret -> a key that is good for 24 hours; only for shops in the organisation that owns the app
            try: self._tok = self._call("POST", f"https://{self._shop()}/admin/oauth/access_token", data={"grant_type": "client_credentials", "client_id": self.key, "client_secret": self.sec}).get("access_token")
            except CMSError as e:
                if e.status == 400 and "gave no access" not in str(e): raise CMSError("Shopify refused the key (code 400). Check it under Connections", 400) from None
                raise
            if not self._tok: raise CMSError("Shopify gave no access. The app must be installed and belong to the same organisation as the shop")
        r = self._call("POST", f"https://{self._shop()}/admin/api/{SHOPIFY_VERSION}/graphql.json", headers={"X-Shopify-Access-Token": self._tok}, json={"query": q, "variables": v})
        errs = r.get("errors")
        if errs:
            t = json.dumps(errs)
            if "ACCESS_DENIED" in t or "Access denied" in t: raise CMSError("Shopify refused the key: it needs permission to read and write blog content (read_content, write_content)", 403)
            if "THROTTLED" in t: raise CMSError("Shopify is busy (THROTTLED)", 429)
            raise CMSError("Shopify answered with an error: " + t[:200])
        if not isinstance(r.get("data"), dict): raise CMSError("Shopify gave an answer we cannot read")
        return r["data"]
    def _blog(self, blogs):
        want = str(self.c.get("blog") or "").strip().lower()
        blog = next((b for b in blogs if want in (b["handle"].lower(), b["title"].lower())), None) if want else (blogs[0] if blogs else None)
        if not blog: raise CMSError("That blog was not found in the Shopify store" if want else "The Shopify store has no blog yet. That blog was not found in the Shopify store")
        return blog
    FIND = """query($blog: ID!, $q: String!) { articles(first: 20, query: $q) { nodes { id handle blog { id } mark: metafield(namespace: "seo_agent", key: "post_id") { value } } }
      blog(id: $blog) { articles(first: 50, reverse: true) { nodes { id handle mark: metafield(namespace: "seo_agent", key: "post_id") { value } } } } }"""      # the search can be some seconds behind, the blog's own list is not
    def _shopify_find(self, p, blog):
        """(id of our article or None, taken addresses)."""
        slugs = self._slugs(p); q = f"blog_id:{blog['id'].rsplit('/', 1)[-1]} AND (" + " OR ".join(f"handle:'{s}'" for s in slugs if re.fullmatch(r"[\w-]+", s)) + ")"
        d = self._gql(self.FIND, {"blog": blog["id"], "q": q}); seen = [a for a in d["articles"]["nodes"] if (a.get("blog") or {}).get("id") == blog["id"]] + ((d.get("blog") or {}).get("articles") or {}).get("nodes", [])
        return next((a["id"] for a in seen if (a.get("mark") or {}).get("value") == self._mark(p)), None), {a["handle"] for a in seen}
    def _shopify_save(self, p, a, blog, rid=None, slug=None):
        """-> (article, None) or (None, error code). Every other refusal is raised."""
        if rid: r = self._gql("mutation($id: ID!, $a: ArticleUpdateInput!) { r: articleUpdate(id: $id, article: $a) { article { id handle blog { handle } } userErrors { code field message } } }", {"id": rid, "a": a})["r"]
        else:
            a = {**a, "handle": slug, "blogId": blog["id"], "author": {"name": self.c.get("author") or self.site.get("domain")}}
            if p.get("images"): a["image"] = {"url": p["images"][0]["url"], "altText": p["images"][0].get("alt") or p["title"]}
            r = self._gql("mutation($a: ArticleCreateInput!) { r: articleCreate(article: $a) { article { id handle blog { handle } } userErrors { code field message } } }", {"a": a})["r"]
        errs = r.get("userErrors") or []
        if errs or not r.get("article"):
            code = next((e.get("code") for e in errs if e.get("code") in ("NOT_FOUND", "TAKEN")), None) or ("NOT_FOUND" if rid and re.search(r"(?i)does not exist|not found", " ".join(str(e.get("message")) for e in errs)) else None)
            if code: return None, code
            raise CMSError("Shopify answered with an error: " + ("; ".join(str(e.get("message")) for e in errs) or "no article was made")[:200])
        return r["article"], None
    def _shopify_post(self, p):
        blog = self._blog(self._gql("{ blogs(first: 50) { nodes { id handle title } } }", {})["blogs"]["nodes"]); field = lambda ns, k, v: {"namespace": ns, "key": k, "type": "single_line_text_field", "value": " ".join(v.split())}
        a = {"title": p["title"], "body": p["html"], "summary": html.escape(p.get("meta_description") or ""), "isPublished": True,
             "metafields": [field("global", k, v) for k, v in (("title_tag", p.get("meta_title")), ("description_tag", p.get("meta_description"))) if v] + [field("seo_agent", "post_id", self._mark(p))]}
        rid = str(p.get("remote_id") or ""); art = None
        if rid.startswith("gid://shopify/Article/"):
            art, err = self._shopify_save(p, a, blog, rid)      # NOT_FOUND: it was deleted in the shop
            if err == "TAKEN": raise CMSError("Shopify answered with an error: this address is already used by another article there")
        for _ in range(0 if art else 2):
            rid, taken = self._shopify_find(p, blog); slug = next((s for s in self._slugs(p) if s not in taken), None)
            if not rid and not slug: raise CMSError(f"Shopify: the address /{p['slug']} is already used by another article there")
            art, err = self._shopify_save(p, a, blog, rid, slug)
            if art: break
            p = {**p, "slug": f"{p['slug']}-{p['id']}"} if err == "TAKEN" and not p["slug"].endswith(f"-{p['id']}") else p      # taken by an article the search did not show
        if not art: raise CMSError(f"Shopify: the address /{p['slug']} is already used by another article there")
        return art["id"], f"{self.base}/blogs/{(art.get('blog') or blog)['handle']}/{art['handle']}"

    # ---- Webhook: Zapier, Make, Wix, Squarespace, Framer or your own code. `id` is the same for every message about a post, so the other side can tell a new post from a repeated or changed one.
    def _webhook_post(self, p):
        rid = p.get("remote_id") or f"post-{p['id']}"
        body = json.dumps({"event": "post.update" if p.get("publish_url") else "post.publish", "id": rid, "title": p["title"], "slug": p["slug"], "html": p["html"], "meta_title": p.get("meta_title"), "meta_description": p.get("meta_description"),
                           "images": p.get("images") or [], "published_at": p.get("published_at"), "domain": self.site.get("domain")}, default=str).encode(); ts = str(int(time.time()))
        r = self._call("POST", str(self.c.get("url") or ""), data=body, headers={"Content-Type": "application/json", "X-SEO-Timestamp": ts, "X-SEO-Signature": "sha256=" + hmac.new(self.sec.encode(), ts.encode() + b"." + body, hashlib.sha256).hexdigest()})
        u = r.get("url") if isinstance(r, dict) else None; pat = str(self.c.get("url_pattern") or "")
        if not (isinstance(u, str) and re.match(r"https://[^\s\"'<>]+$", u)): u = p.get("publish_url") or (pat.replace("{slug}", p["slug"]) if pat.startswith("https://") and "{slug}" in pat else f"{self.base}/blog/{p['slug']}")
        return rid, u

    # ---- "Test connection": reads only, changes nothing. -> [(step, detail)], raises CMSError with the problem
    def check(self): return getattr(self, "_check_" + self.platform)()
    def _check_ghost(self):
        r = self._call("GET", self._ghost("posts/?limit=1&fields=id"), headers=self._gh())      # not site/: that one answers without a key
        if not isinstance(r, dict) or "posts" not in r: raise CMSError("Ghost gave an answer we cannot read. Check the address under Connections")
        return [("Key", "Ghost accepted the key.")]
    def _check_webflow(self):
        _, col, f, body = self._collection(); self._webflow_data({"title": "x", "slug": "x", "html": "x", "meta_title": "x", "meta_description": "x", "images": [{"url": "x"}]}, f, body)
        return [("Key", "Webflow accepted the key."), ("Collection", f"Found the collection {col.get('displayName') or col.get('slug')}. Articles go into the field {f[body].get('displayName') or body}."), ("Permission", "The permission to write can only be seen with the first post.")]
    def _check_shopify(self):
        d = self._gql("{ shop { name } blogs(first: 50) { nodes { id handle title } } currentAppInstallation { accessScopes { handle } } }", {}); have = {s["handle"] for s in (d.get("currentAppInstallation") or {}).get("accessScopes") or []}
        if not have & WRITE_SCOPES: raise CMSError("Shopify refused the key: it needs permission to read and write blog content (read_content, write_content)", 403)
        blog = self._blog(d["blogs"]["nodes"]); return [("Key", f"Connected to the shop {(d.get('shop') or {}).get('name') or ''}."), ("Blog", f"Articles go to the blog {blog['title']}.")]
    def _check_webhook(self):
        from .extras import public_host
        u = urlparse(str(self.c.get("url") or "")); pat = self.c.get("url_pattern")
        if u.scheme != "https" or not public_host(u.hostname or ""): raise CMSError("The Webhook address must be a public https address")
        if pat and not (str(pat).startswith("https://") and "{slug}" in str(pat)): raise CMSError("The Webhook address pattern must start with https:// and contain {slug}")
        return [("Address", "The address looks right. Nothing was sent: the first approved post is the real test.")]
