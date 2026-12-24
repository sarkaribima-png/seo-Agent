"""PHP / file-style blog layouts for the FTP adapter (static.py). Uses an in-memory fake server: no network."""
import re, pytest
from seo_agent import static


class FakeRemote:
    def __init__(self, files): self.f = dict(files)
    def connect(self): return self
    def read(self, p): return self.f.get(p)
    def write(self, p, b): self.f[p] = b
    def listdir(self, d): return []


TEMPLATE_PHP = ('<?php include "inc/head.php"; ?><html><head><title>Old</title><meta name="description" content="old"></head><body>'
                '<?php include "inc/menu.php"; ?><main><h1>First</h1><p>old text</p></main><footer>F</footer></body></html>')
RENDERED = '<html><head><title>Rendered</title></head><body><nav>Menu</nav><main><p>old</p></main><footer>F</footer></body></html>'
INDEX = "<html><body><h1>Blog</h1><!--SAB-POSTS--><article>older</article></body></html>"
SITEMAP = '<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"></urlset>'
POST = {"slug": "my-post", "title": "My post", "html": "<p>Body text</p>", "meta_description": "A short meta.", "meta_title": "My post title", "images": []}


def mk(monkeypatch, files, **cfg):
    for k in ("HOST", "USER", "PASSWORD"): monkeypatch.setenv("TST_FTP_" + k, "x")
    site = {"id": "tst", "wp_base": "https://x.in", "secrets_prefix": "TST", "ftp_root": "", **cfg}
    s = static.Static(site); s.r = FakeRemote({"/" + k.lstrip("/"): v for k, v in files.items()}); return s


def test_default_layout_unchanged(monkeypatch):
    s = mk(monkeypatch, {"blog/first/index.html": TEMPLATE_PHP.encode(), "blog/index.html": INDEX.encode(), "sitemap.xml": SITEMAP.encode()}, template_url="https://x.in/blog/first/")
    url, notes = s.publish_post(POST)
    assert url == "https://x.in/blog/my-post/" and notes == []
    assert "Body text" in s.r.f["/blog/my-post/index.html"].decode()
    assert url in s.r.f["/blog/index.html"].decode() and url in s.r.f["/sitemap.xml"].decode()


def test_php_file_layout_source_mode(monkeypatch):
    s = mk(monkeypatch, {"blog/first.php": TEMPLATE_PHP.encode(), "blog/index.php": INDEX.encode(), "sitemap.xml": SITEMAP.encode()},
           template_url="https://x.in/blog/first.php", post_layout="file", post_ext="php")
    url, notes = s.publish_post(POST)
    assert url == "https://x.in/blog/my-post.php" and notes == []
    out = s.r.f["/blog/my-post.php"].decode()
    assert 'include "inc/head.php"' in out and 'include "inc/menu.php"' in out          # PHP includes of the template are kept
    assert "Body text" in out and "old text" not in out and f'rel="canonical" href="{url}"' in out
    assert "<title>My post title</title>" in out
    assert url in s.r.f["/blog/index.php"].decode() and url in s.r.f["/sitemap.xml"].decode()


def test_rendered_mode_gives_plain_html_without_php(monkeypatch):
    class R:
        text = RENDERED
        def raise_for_status(self): pass
    monkeypatch.setattr(static.requests, "get", lambda *a, **k: R())
    s = mk(monkeypatch, {"blog/index.php": INDEX.encode(), "sitemap.xml": SITEMAP.encode()}, template_url="https://x.in/blog/first.php", template_mode="rendered", post_layout="file", post_ext="php")
    url, _ = s.publish_post(POST)
    out = s.r.f["/blog/my-post.php"].decode()
    assert "<?php" not in out and "<nav>Menu</nav>" in out and "Body text" in out and "old</p>" not in out


def test_no_duplicate_card_and_missing_marker_note(monkeypatch):
    files = {"blog/first.php": TEMPLATE_PHP.encode(), "blog/index.php": INDEX.encode(), "sitemap.xml": SITEMAP.encode()}
    s = mk(monkeypatch, files, template_url="https://x.in/blog/first.php", post_layout="file", post_ext="php")
    s.publish_post(POST); s.publish_post(POST)
    assert s.r.f["/blog/index.php"].decode().count("my-post.php") == 1 and s.r.f["/sitemap.xml"].decode().count("my-post.php") == 1
    s2 = mk(monkeypatch, {**files, "blog/index.php": b"<html><body>no marker</body></html>"}, template_url="https://x.in/blog/first.php", post_layout="file", post_ext="php")
    assert any("SAB-POSTS" in n for n in s2.publish_post(POST)[1])


def test_explicit_blog_index_and_missing_index(monkeypatch):
    s = mk(monkeypatch, {"blog/first.html": TEMPLATE_PHP.encode(), "blog/list.php": INDEX.encode(), "blog/index.html": b"<!--SAB-POSTS-->"}, template_url="https://x.in/blog/first.html", blog_index="list.php", post_layout="file")
    url, _ = s.publish_post(POST)
    assert url == "https://x.in/blog/my-post.html" and url in s.r.f["/blog/list.php"].decode() and b"my-post" not in s.r.f["/blog/index.html"]
    s3 = mk(monkeypatch, {"blog/first.html": TEMPLATE_PHP.encode()}, template_url="https://x.in/blog/first.html")
    assert "no blog index page found" in s3.publish_post(POST)[1]


# ---- sitemap lists an old domain / page missing from sitemap ----
def _sm(hosts_paths):
    return ('<?xml version="1.0"?><urlset>' + "".join(f"<url><loc>{u}</loc></url>" for u in hosts_paths) + "</urlset>")


class _Resp:
    def __init__(self, t): self.text = t
    def raise_for_status(self): pass


class _WalkRemote(FakeRemote):
    def listdir(self, d):
        d = d.rstrip("/") or "/"; names = {}
        for k in self.f:
            if k.startswith(d + "/") if d != "/" else True:
                rest = k[len(d):].lstrip("/").split("/")
                names[rest[0]] = len(rest) > 1
        return list(names.items())


def test_alias_domain_in_sitemap_maps_to_this_site(monkeypatch):
    monkeypatch.setattr(static.requests, "get", lambda url, **k: _Resp(_sm(["https://drashishkhare.com/contact.html", "https://drashishkhare.com/"])))
    s = mk(monkeypatch, {"contact.html": b"<html><head><title>T</title></head><body>x</body></html>"}, wp_base="https://shop.in", host_aliases="drashishkhare.com")
    ids = s.all_ids(); pid = s.pid("https://shop.in/contact.html")
    assert pid in ids and s.urls[pid] == "https://shop.in/contact.html"


def test_other_domain_without_alias_is_still_ignored_but_walk_finds_the_file(monkeypatch):
    monkeypatch.setattr(static.requests, "get", lambda url, **k: _Resp(_sm(["https://old.com/contact.html"])))
    s = mk(monkeypatch, {"contact.html": b"<html><head><title>T</title></head><body>x</body></html>"}, wp_base="https://shop.in")
    s.r = _WalkRemote(s.r.f)
    assert s.all_ids() == [s.pid("https://shop.in/contact.html")]   # nothing usable in the sitemap: the folder walk finds the file
    pid = s.pid("https://shop.in/contact.html"); assert s._url_of(pid) == "https://shop.in/contact.html"


def test_clear_error_when_ftp_folder_is_wrong(monkeypatch):
    monkeypatch.setattr(static.requests, "get", lambda url, **k: _Resp(_sm([])))
    s = mk(monkeypatch, {"elsewhere/readme.txt": b"x"}, wp_base="https://shop.in"); s.r = _WalkRemote(s.r.f)
    with pytest.raises(RuntimeError, match="ftp_root"): s._url_of(s.pid("https://shop.in/contact.html"))


def test_listdir_falls_back_to_LIST_when_mlsd_is_not_supported():
    class C:
        def mlsd(self, d, facts=None): raise Exception("500 unknown command")
        def retrlines(self, cmd, cb):
            for l in ("drwxr-xr-x 2 u g 4096 Dec 1 10:00 blog", "-rw-r--r-- 1 u g 120 Dec 1 10:00 contact.html", "drwxr-xr-x 2 u g 4096 Dec 1 10:00 ."): cb(l)
    r = static.Remote("ftp", "h", "u", "p"); r.c = C()
    assert sorted(r.listdir("/")) == [("blog", True), ("contact.html", False)] and r.last_error is None


def test_listdir_reports_why_it_failed():
    class C:
        def mlsd(self, d, facts=None): raise Exception("550 no such dir")
        def retrlines(self, cmd, cb): raise Exception("550 no such dir")
    r = static.Remote("ftp", "h", "u", "p"); r.c = C()
    assert r.listdir("/x") == [] and "LIST failed" in r.last_error


def test_blog_index_at_web_root_and_flat_html_posts(monkeypatch):
    page = "<html><head><title>T</title></head><body><main><h1>About</h1><p>x</p></main></body></html>"
    s = mk(monkeypatch, {"about.html": page.encode(), "blog.html": b"<html><body><h1>Blog</h1><!--SAB-POSTS--></body></html>", "sitemap.xml": SITEMAP.encode()},
           template_url="https://x.in/about.html", post_layout="file", post_ext="html", blog_index="/blog.html")
    url, notes = s.publish_post(POST)
    assert url == "https://x.in/blog/my-post.html" and notes == []
    assert "Body text" in s.r.f["/blog/my-post.html"].decode() and f'rel="canonical" href="{url}"' in s.r.f["/blog/my-post.html"].decode()
    assert url in s.r.f["/blog.html"].decode()


def test_custom_card_and_placeholder_replaced(monkeypatch):
    page = "<html><head><title>T</title></head><body><main><h1>About</h1></main></body></html>"
    idx = ('<div class="blog-grid"><!--SAB-POSTS--><article class="blog-card" data-sab-placeholder><h3>My &amp; post!</h3></article>'
           '<article class="blog-card"><h3>Other</h3></article></div>')
    card = '<article class="blog-card"><a class="blog-img" href="{url}"><img src="{img}"></a><h3><a href="{url}">{title}</a></h3><p>{desc}</p><span>{date} {read} {cat}</span><a class="blog-more" href="{url}">Read more</a></article>'
    s = mk(monkeypatch, {"about.html": page.encode(), "blog.html": idx.encode()}, template_url="https://x.in/about.html", post_layout="file", blog_index="/blog.html",
           card_html=card, default_category="Guides")
    url, _ = s.publish_post({**POST, "title": "My & post!", "published_at": "2026-12-13T05:00:00+00:00", "html": "<p>" + "word " * 400 + "</p>"})
    out = s.r.f["/blog.html"].decode()
    assert out.count('href="https://x.in/blog/my-post.html"') == 3 and "Read more" in out and "13 Dec 2026 2 min read Guides" in out
    assert "data-sab-placeholder" not in out and "<h3>Other</h3>" in out and "<img" not in out      # no image given: empty <img src=""> is dropped


LANDING = ('<html><head><title>About</title><meta name="description" content="x"></head><body>'
           '<header id="hdr"><nav>Menu</nav></header><section class="phero"><h1>About the doctor</h1></section>'
           '<section class="sec"><div class="proc-cards"><article class="pcard"><h3>Tummy tuck</h3></article><article class="pcard"><h3>Rhinoplasty</h3></article></div></section>'
           '<section id="reviews"><p>Great doctor</p></section><section id="faq"><h2>FAQ</h2></section>'
           '<footer class="footer">Foot</footer><script>var x=1</script></body></html>')


def test_landing_page_template_keeps_header_footer_and_not_cards(monkeypatch):
    """A template with no <main> must not drop the post inside the first <article> (a procedure card)."""
    s = mk(monkeypatch, {"blog.html": b'<div><!--SAB-POSTS--></div>', "about.html": LANDING.encode(), "sitemap.xml": SITEMAP.encode()},
           template_url="https://x.in/about.html", post_layout="file", blog_index="/blog.html")
    h = s.build_post_page({**POST, "published_at": "2026-12-20T10:00:00+00:00"}, "https://x.in/blog/my-post.html")
    assert "<nav>Menu</nav>" in h and "Foot</footer>" in h and "var x=1" in h          # site header, footer and scripts kept
    assert "pcard" not in h and "Great doctor" not in h and "About the doctor" not in h  # no template cards, reviews, hero
    assert h.count("<h1>") == 1 and "Body text" in h and "Published 20 December 2026" in h
    assert h.index("</header>") < h.index("sab-post") < h.index("<footer")


def test_noindex_template_never_makes_noindex_post(monkeypatch):
    t = '<html><head><title>T</title><meta name="robots" content="noindex"/></head><body><header>H</header><!--SAB-CONTENT-->x<!--/SAB-CONTENT--><footer>F</footer></body></html>'
    s = mk(monkeypatch, {"t.html": t.encode(), "blog.html": b"<!--SAB-POSTS-->", "sitemap.xml": SITEMAP.encode()}, template_url="https://x.in/t.html", post_layout="file", blog_index="/blog.html")
    h = s.build_post_page({**POST, "published_at": "2026-12-20T10:00:00+00:00"}, "https://x.in/blog/my-post.html")
    assert "noindex" not in h and h.count('name="robots"') == 1 and "index,follow" in h
