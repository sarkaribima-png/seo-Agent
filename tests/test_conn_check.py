from seo_agent import conn_check as cc


def test_private_hosts_blocked():
    for h in ["localhost", "127.0.0.1", "10.0.0.5", "192.168.1.1", "169.254.169.254", "::1"]:
        assert cc.host_is_public(h)[0] is False, h


def test_scrub_removes_secrets_and_url_creds():
    s = cc.scrub("fail for hunter22 at ftp://bob:hunter22@h/x", ["hunter22"])
    assert "hunter22" not in s


def test_wordpress_private_address_refused_without_request(monkeypatch):
    monkeypatch.setattr(cc.requests, "get", lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not fetch")))
    r = cc.check({"type": "wordpress", "base": "http://127.0.0.1", "wp_user": "u", "wp_app_password": "p"})
    assert not r["ok"] and "private" in r["summary"]


def test_ftp_rejects_url_as_host():
    r = cc.check({"type": "html", "ftp_host": "ftp://x.com/a", "ftp_user": "u", "ftp_password": "p"})
    assert not r["ok"] and "just a name" in r["summary"]


class R:
    def __init__(s, c, t="<html>"): s.status_code = c; s.text = t


def _wp(monkeypatch, ping):
    monkeypatch.setattr(cc, "host_is_public", lambda h: (True, ""))
    monkeypatch.setattr(cc.requests, "get", lambda url, **k: R(200) if url.endswith("/wp-json/") else R(ping))


def test_wp_ok(monkeypatch):
    _wp(monkeypatch, 200); r = cc.check({"type": "wordpress", "base": "x.com", "wp_user": "u", "wp_app_password": "pppp"}); assert r["ok"]


def test_wp_bad_password_plain_english(monkeypatch):
    _wp(monkeypatch, 401); r = cc.check({"type": "wordpress", "base": "x.com", "wp_user": "u", "wp_app_password": "pppp"})
    assert not r["ok"] and "application password" in r["summary"].lower() and "pppp" not in str(r)


def test_wp_plugin_missing(monkeypatch):
    _wp(monkeypatch, 404); r = cc.check({"type": "wordpress", "base": "x.com", "wp_user": "u", "wp_app_password": "pppp"})
    assert "plugin" in r["summary"].lower()
