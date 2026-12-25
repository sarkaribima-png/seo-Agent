"""Encrypted credentials vault.

Secrets (WordPress app password, FTP login ...) are stored in Supabase table site_credentials as AES-256-GCM ciphertext.
The only key is the environment variable SEO_VAULT_KEY (32 random bytes, base64 or 64 hex chars; make one with `python -m seo_agent.vault genkey`).
Optional SEO_VAULT_KEY_OLD lets you rotate: decrypt tries the current key, then the old one; `rotate` re-encrypts everything.

Format  : "v1." + base64url( nonce(12) || ciphertext || tag(16) ).  The same format is written by the dashboard (Node crypto).
Binding : GCM additional data = "<site_id>|<kind>", so a stored value cannot be moved to another site or secret and still decrypt.
Safety  : plaintext is never printed, logged or put in an exception message. The CLI shows only masked values unless --reveal.

CLI (value is read from stdin / a hidden prompt, never from argv, so it does not land in shell history or `ps`):
  python -m seo_agent.vault genkey
  python -m seo_agent.vault encrypt SITE KIND            -> prints ciphertext
  python -m seo_agent.vault decrypt SITE KIND CIPHERTEXT [--reveal]
  python -m seo_agent.vault put SITE KIND                -> encrypts and saves to Supabase
  python -m seo_agent.vault status [SITE]                -> which secrets are saved (never values)
  python -m seo_agent.vault rotate                       -> re-encrypt every row from SEO_VAULT_KEY_OLD to SEO_VAULT_KEY
"""
import os, re, sys, json, base64, binascii, getpass
from datetime import datetime, timezone

KINDS = ("wp_user", "wp_app_password", "ftp_host", "ftp_user", "ftp_password", "cms_key", "cms_secret", "citestream_key", "gmb_key")      # same list as dash/lib/vault.ts
# GitHub-secret style name suffix -> vault kind (what wp.secret() / static.Static ask for)
SUFFIX = {"_WP_USER": "wp_user", "_WP_APP_PASSWORD": "wp_app_password", "_FTP_HOST": "ftp_host", "_FTP_USER": "ftp_user", "_FTP_PASSWORD": "ftp_password",
          "_CMS_KEY": "cms_key", "_CMS_SECRET": "cms_secret", "_CITESTREAM_KEY": "citestream_key", "_GMB_KEY": "gmb_key"}
PREFIX = "v1."
MAX_PLAINTEXT = 4096


class VaultError(Exception):
    """Messages are fixed plain-English strings; they never contain a secret or a key."""


def _b64d(s):
    s = s.strip().replace("+", "-").replace("/", "_"); s += "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s)


def parse_key(raw):
    """32-byte key from base64/base64url or 64 hex chars. Anything else is rejected (no silent padding or hashing of weak text)."""
    if not raw or not raw.strip(): raise VaultError("SEO_VAULT_KEY is not set")
    raw = raw.strip()
    try:
        k = binascii.unhexlify(raw) if len(raw) == 64 and all(c in "0123456789abcdefABCDEF" for c in raw) else _b64d(raw)
    except (binascii.Error, ValueError):
        raise VaultError("SEO_VAULT_KEY is not valid (use 32 random bytes as base64 or 64 hex characters)")
    if len(k) != 32: raise VaultError("SEO_VAULT_KEY must be exactly 32 bytes (make one with: python -m seo_agent.vault genkey)")
    return k


def _env(name):
    """env var, falling back to the SECRETS_JSON blob the workflows pass (same convention as wp.secret)."""
    v = os.environ.get(name)
    if v: return v
    try: return (json.loads(os.environ.get("SECRETS_JSON") or "{}")).get(name)
    except ValueError: return None


def master_key(): return parse_key(_env("SEO_VAULT_KEY"))
def old_key():
    r = _env("SEO_VAULT_KEY_OLD"); return parse_key(r) if r else None


def _aad(site_id, kind): return f"{site_id}|{kind}".encode()


def encrypt(plaintext, site_id, kind, key=None):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if kind not in KINDS: raise VaultError("unknown credential kind")
    if not isinstance(plaintext, str) or not plaintext: raise VaultError("nothing to encrypt")
    b = plaintext.encode()
    if len(b) > MAX_PLAINTEXT: raise VaultError("value is too long")
    nonce = os.urandom(12)   # random 96-bit nonce per encryption; fine for a handful of rarely-written rows
    ct = AESGCM(key or master_key()).encrypt(nonce, b, _aad(site_id, kind))
    return PREFIX + base64.urlsafe_b64encode(nonce + ct).decode().rstrip("=")


def decrypt(token, site_id, kind, key=None):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.exceptions import InvalidTag
    if not isinstance(token, str) or not token.startswith(PREFIX): raise VaultError("stored value has an unknown format")
    try: raw = _b64d(token[len(PREFIX):])
    except (binascii.Error, ValueError): raise VaultError("stored value is damaged")
    if len(raw) < 12 + 16 + 1: raise VaultError("stored value is damaged")
    nonce, ct = raw[:12], raw[12:]
    keys = [key] if key else [k for k in (master_key(), old_key()) if k]
    for k in keys:
        try: return AESGCM(k).decrypt(nonce, ct, _aad(site_id, kind)).decode()
        except InvalidTag: continue
    raise VaultError("could not decrypt: wrong key, or the stored value was changed or belongs to another site")


def mask(v): return "*" * min(len(v), 8) + f" ({len(v)} chars)"


# ---------- loader: used by wp.secret() when the GitHub secret is missing ----------
_cache = {}


def _split(name):
    for suf, kind in SUFFIX.items():
        if name.endswith(suf) and len(name) > len(suf): return name[: -len(suf)], kind
    return None, None


def _site_for_prefix(prefix):
    from . import sb
    for q in ({"secrets_prefix": f"eq.{prefix}"}, {"id": f"eq.{prefix.lower()}"}):   # sites with no stored prefix use id.upper()
        try:
            r = sb.select("sites", select="id", limit=1, **q)
            if r: return r[0]["id"]
        except Exception: pass
    return None


def from_vault(name):
    """Value of a GitHub-style secret name (e.g. KALOSA_WP_USER) from the vault, or None. Never raises, never logs values."""
    if name in _cache: return _cache[name]
    prefix, kind = _split(name); val = None
    if kind and _env("SEO_VAULT_KEY") and os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_KEY"):
        try:
            from . import sb
            site = _site_for_prefix(prefix)
            if site:
                rows = sb.select("site_credentials", select="ciphertext", site_id=f"eq.{site}", kind=f"eq.{kind}", limit=1)
                if rows: val = decrypt(rows[0]["ciphertext"], site, kind)
        except VaultError as e: print(f"note: vault: {name}: {e}")           # fixed text only
        except Exception: print(f"note: vault: {name}: could not be read")  # no exception text (could echo a URL)
    if val and os.environ.get("GITHUB_ACTIONS") == "true": print(f"::add-mask::{val}")   # runner hides it from every later log line (GitHub only masks secrets it knows about)
    _cache[name] = val
    return val


def tested_address(name):
    """The address this saved key was tested with, or None. The dashboard writes it at the end of last_test_msg (dash/lib/toolStore.ts), a column that only the server can write."""
    from . import sb
    prefix, kind = _split(name); site = _site_for_prefix(prefix) if kind else None
    rows = sb.select("site_credentials", select="last_test_msg", site_id=f"eq.{site}", kind=f"eq.{kind}", limit=1) if site else []
    m = re.search(r" Checked with (\S+)$", str(rows[0].get("last_test_msg") or "")) if rows else None
    return m.group(1) if m else None


def clear_cache(): _cache.clear()


# ---------- storage helpers ----------
def put(site_id, kind, plaintext, actor=None):
    from . import sb
    row = {"site_id": site_id, "kind": kind, "ciphertext": encrypt(plaintext, site_id, kind), "updated_at": datetime.now(timezone.utc).isoformat()}
    if actor: row["updated_by"] = actor
    sb.upsert("site_credentials", [row], "site_id,kind")
    try: sb.insert("vault_audit", [{"site_id": site_id, "kind": kind, "action": "put", "ok": True}])
    except Exception: pass
    _cache.clear()


def status(site_id=None):
    from . import sb
    q = {"select": "site_id,kind,updated_at,last_test_ok,last_test_msg"}
    if site_id: q["site_id"] = f"eq.{site_id}"
    return sb.select("site_credentials", **q)


def rotate():
    from . import sb
    new, old = master_key(), old_key()
    if not old: raise VaultError("set SEO_VAULT_KEY_OLD to the previous key first")
    n = 0
    for r in sb.select("site_credentials", select="site_id,kind,ciphertext"):
        pt = decrypt(r["ciphertext"], r["site_id"], r["kind"], key=old)
        sb.upsert("site_credentials", [{"site_id": r["site_id"], "kind": r["kind"], "ciphertext": encrypt(pt, r["site_id"], r["kind"], key=new),
                                         "key_version": 2, "updated_at": datetime.now(timezone.utc).isoformat()}], "site_id,kind"); n += 1
    return n


def _read_value():
    return (sys.stdin.read().strip() if not sys.stdin.isatty() else getpass.getpass("Value (hidden): ").strip())


def main(argv):
    a = [x for x in argv if not x.startswith("--")]; reveal = "--reveal" in argv
    try:
        if not a: print(__doc__); return 2
        c = a[0]
        if c == "genkey": print(base64.urlsafe_b64encode(os.urandom(32)).decode()); return 0
        if c == "encrypt" and len(a) == 3: print(encrypt(_read_value(), a[1], a[2])); return 0
        if c == "decrypt" and len(a) == 4:
            v = decrypt(a[3], a[1], a[2]); print(v if reveal else mask(v) + "  (add --reveal to print it)"); return 0
        if c == "put" and len(a) == 3: put(a[1], a[2], _read_value()); print("Saved."); return 0
        if c == "status":
            for r in status(a[1] if len(a) > 1 else None): print(r["site_id"], r["kind"], "saved", (r.get("updated_at") or "")[:10], "test:", r.get("last_test_ok"))
            return 0
        if c == "rotate": print(f"Re-encrypted {rotate()} value(s)."); return 0
        print(__doc__); return 2
    except VaultError as e: print("Error:", e); return 1


if __name__ == "__main__": sys.exit(main(sys.argv[1:]))
