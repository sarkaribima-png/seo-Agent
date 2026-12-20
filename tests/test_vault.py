import base64, os, json, subprocess, sys
import pytest
from seo_agent import vault
from seo_agent.vault import VaultError

KEY = base64.urlsafe_b64encode(bytes(range(32))).decode()
KEY2 = base64.urlsafe_b64encode(bytes(range(1, 33))).decode()


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("SEO_VAULT_KEY", KEY); monkeypatch.delenv("SEO_VAULT_KEY_OLD", raising=False); vault.clear_cache()


def test_roundtrip():
    t = vault.encrypt("s3cr3t pass word", "kalosa", "wp_app_password")
    assert t.startswith("v1.") and "s3cr3t" not in t
    assert vault.decrypt(t, "kalosa", "wp_app_password") == "s3cr3t pass word"


def test_unique_nonce():
    assert vault.encrypt("x", "a", "ftp_user") != vault.encrypt("x", "a", "ftp_user")


def test_hex_key_accepted(monkeypatch):
    monkeypatch.setenv("SEO_VAULT_KEY", bytes(range(32)).hex())
    assert vault.decrypt(vault.encrypt("v", "a", "ftp_user"), "a", "ftp_user") == "v"


def test_unicode():
    assert vault.decrypt(vault.encrypt("pässwörd-日本", "a", "ftp_password"), "a", "ftp_password") == "pässwörd-日本"


@pytest.mark.parametrize("pos", [0, 5, 20, -1])
def test_tamper_ciphertext_rejected(pos):
    t = vault.encrypt("secret-value", "a", "ftp_user")
    body = bytearray(base64.urlsafe_b64decode(t[3:] + "=" * (-len(t[3:]) % 4))); body[pos] ^= 1
    bad = "v1." + base64.urlsafe_b64encode(bytes(body)).decode().rstrip("=")
    with pytest.raises(VaultError) as e: vault.decrypt(bad, "a", "ftp_user")
    assert "secret-value" not in str(e.value)


def test_moved_to_other_site_or_kind_rejected():
    t = vault.encrypt("v", "siteA", "ftp_user")
    with pytest.raises(VaultError): vault.decrypt(t, "siteB", "ftp_user")
    with pytest.raises(VaultError): vault.decrypt(t, "siteA", "ftp_password")


def test_wrong_key_rejected(monkeypatch):
    t = vault.encrypt("v", "a", "ftp_user"); monkeypatch.setenv("SEO_VAULT_KEY", KEY2)
    with pytest.raises(VaultError): vault.decrypt(t, "a", "ftp_user")


def test_old_key_still_decrypts_for_rotation(monkeypatch):
    t = vault.encrypt("v", "a", "ftp_user"); monkeypatch.setenv("SEO_VAULT_KEY", KEY2); monkeypatch.setenv("SEO_VAULT_KEY_OLD", KEY)
    assert vault.decrypt(t, "a", "ftp_user") == "v"


@pytest.mark.parametrize("bad", ["", "short", "A" * 10, "!!!!", bytes(16).hex(), base64.b64encode(bytes(16)).decode()])
def test_bad_keys_rejected(bad, monkeypatch):
    monkeypatch.setenv("SEO_VAULT_KEY", bad)
    with pytest.raises(VaultError): vault.encrypt("v", "a", "ftp_user")


@pytest.mark.parametrize("tok", ["", "garbage", "v2.abc", "v1.", "v1.AAAA", None])
def test_malformed_tokens(tok):
    with pytest.raises(VaultError): vault.decrypt(tok, "a", "ftp_user")


def test_bad_inputs():
    with pytest.raises(VaultError): vault.encrypt("", "a", "ftp_user")
    with pytest.raises(VaultError): vault.encrypt("v", "a", "root_password")
    with pytest.raises(VaultError): vault.encrypt("x" * 5000, "a", "ftp_user")


def test_error_messages_never_contain_secret_or_key(monkeypatch):
    t = vault.encrypt("hunter2-secret", "a", "ftp_user"); monkeypatch.setenv("SEO_VAULT_KEY", KEY2)
    with pytest.raises(VaultError) as e: vault.decrypt(t, "a", "ftp_user")
    assert "hunter2" not in str(e.value) and KEY not in str(e.value) and KEY2 not in str(e.value)
    monkeypatch.setenv("SEO_VAULT_KEY", "nope-" + KEY2[:5])
    with pytest.raises(VaultError) as e: vault.encrypt("v", "a", "ftp_user")
    assert KEY2[:5] not in str(e.value)


def test_mask_hides_value():
    assert "secret" not in vault.mask("secretvalue")


def test_split_names():
    assert vault._split("KALOSA_WP_APP_PASSWORD") == ("KALOSA", "wp_app_password")
    assert vault._split("A_B_FTP_HOST") == ("A_B", "ftp_host")
    assert vault._split("OPENAI_API_KEY") == (None, None)
    assert vault._split("_WP_USER") == (None, None)


def _fake_db(monkeypatch, site="kalosa", with_row=True, tamper=False):
    from seo_agent import sb
    ct = vault.encrypt("vault-pw", site, "wp_app_password")
    if tamper: ct = ct[:-3] + ("AAA" if not ct.endswith("AAA") else "BBB")
    def select(t, **q):
        if t == "sites": return [{"id": site}] if q.get("secrets_prefix") == "eq.KALOSA" else []
        if t == "site_credentials": return [{"ciphertext": ct}] if with_row and q["kind"] == "eq.wp_app_password" else []
        return []
    monkeypatch.setattr(sb, "select", select)
    monkeypatch.setenv("SUPABASE_URL", "http://x"); monkeypatch.setenv("SUPABASE_SERVICE_KEY", "k"); vault.clear_cache()


def test_loader_reads_vault(monkeypatch):
    _fake_db(monkeypatch); assert vault.from_vault("KALOSA_WP_APP_PASSWORD") == "vault-pw"


def test_loader_missing_returns_none(monkeypatch):
    _fake_db(monkeypatch, with_row=False); assert vault.from_vault("KALOSA_WP_APP_PASSWORD") is None
    assert vault.from_vault("KALOSA_FTP_HOST") is None


def test_loader_tamper_returns_none_and_logs_no_secret(monkeypatch, capsys):
    _fake_db(monkeypatch, tamper=True); assert vault.from_vault("KALOSA_WP_APP_PASSWORD") is None
    out = capsys.readouterr().out; assert "vault-pw" not in out and KEY not in out


def test_loader_without_key_or_db_is_silent_none(monkeypatch):
    monkeypatch.delenv("SEO_VAULT_KEY"); monkeypatch.delenv("SECRETS_JSON", raising=False); vault.clear_cache()
    assert vault.from_vault("KALOSA_WP_USER") is None


def test_loader_key_from_secrets_json(monkeypatch):
    monkeypatch.delenv("SEO_VAULT_KEY"); monkeypatch.setenv("SECRETS_JSON", json.dumps({"SEO_VAULT_KEY": KEY}))
    _fake_db(monkeypatch); assert vault.from_vault("KALOSA_WP_APP_PASSWORD") == "vault-pw"


def test_loader_db_exception_does_not_leak(monkeypatch, capsys):
    from seo_agent import sb
    monkeypatch.setattr(sb, "select", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("https://x/rest?apikey=SERVICEKEY")))
    monkeypatch.setenv("SUPABASE_URL", "http://x"); monkeypatch.setenv("SUPABASE_SERVICE_KEY", "k"); vault.clear_cache()
    assert vault.from_vault("KALOSA_WP_USER") is None and "SERVICEKEY" not in capsys.readouterr().out


def _real_wp():
    import importlib.util, seo_agent
    f = os.path.join(os.path.dirname(seo_agent.__file__), "wp.py")
    spec = importlib.util.spec_from_file_location("seo_agent._wp_real", f); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m


def test_wp_secret_order_env_then_json_then_vault(monkeypatch):
    """Needs patches/wp_secret_vault.patch applied to wp.py (the test run applies it to a copy)."""
    wp = _real_wp(); monkeypatch.setattr(vault, "from_vault", lambda n: "from-vault" if n == "X_WP_USER" else None)
    monkeypatch.setenv("X_WP_USER", "from-env"); assert wp.secret("X_WP_USER") == "from-env"
    monkeypatch.delenv("X_WP_USER"); monkeypatch.setenv("SECRETS_JSON", json.dumps({"X_WP_USER": "from-json"})); assert wp.secret("X_WP_USER") == "from-json"
    monkeypatch.delenv("SECRETS_JSON"); assert wp.secret("X_WP_USER") == "from-vault"
    assert wp.secret("X_NOPE") is None


def test_cli_decrypt_masks_by_default(monkeypatch, capsys):
    t = vault.encrypt("topsecretvalue", "a", "ftp_user")
    assert vault.main(["decrypt", "a", "ftp_user", t]) == 0
    assert "topsecret" not in capsys.readouterr().out
    assert vault.main(["decrypt", "a", "ftp_user", t, "--reveal"]) == 0
    assert "topsecretvalue" in capsys.readouterr().out


def test_loader_masks_value_in_github_logs(monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true"); _fake_db(monkeypatch)
    assert vault.from_vault("KALOSA_WP_APP_PASSWORD") == "vault-pw"
    assert "::add-mask::vault-pw" in capsys.readouterr().out
