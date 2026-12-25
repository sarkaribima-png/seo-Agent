"""'Test connection' for a site: can the agent reach it and log in? Answers in plain English, never leaks a secret.

    from seo_agent.conn_check import check
    r = check({"type": "wordpress", "base": "https://example.com", "wp_user": "...", "wp_app_password": "..."})
    r -> {"ok": bool, "summary": "...", "steps": [{"name": "...", "ok": bool, "detail": "..."}], "fix": "..."}

CLI (credentials from env, e.g. for the owner's helper or CI):  python -m seo_agent.conn_check SITE_ID   (reads the vault)
Network safety: hosts that resolve to private/loopback/link-local addresses are refused (the dashboard calls this with user-typed hosts).
"""
import ipaddress, re, socket, sys
from urllib.parse import urlparse
import requests

TIMEOUT = 15


def scrub(text, secrets):
    """Remove every secret value (and anything that looks like user:pass@) from a message."""
    t = str(text)
    for s in secrets or []:
        if s and len(s) >= 3: t = t.replace(s, "***")
    return re.sub(r"//[^/\s:@]+:[^/\s@]+@", "//***@", t)[:300]


def host_is_public(host):
    """(ok, reason). Blocks localhost, private, link-local, metadata and other non-public addresses (SSRF guard)."""
    try: infos = socket.getaddrinfo(host, None)
    except socket.gaierror: return False, "dns"
    for i in infos:
        ip = ipaddress.ip_address(i[4][0].split("%")[0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified: return False, "private"
    return True, ""


def _norm_base(url):
    u = (url or "").strip()
    if not re.match(r"^https?://", u, re.I): u = "https://" + u
    p = urlparse(u)
    if not p.hostname: return None
    return f"{p.scheme.lower()}://{p.netloc}".rstrip("/")


def _public_or_step(host, label):
    ok, why = host_is_public(host)
    if ok: return None
    if why == "dns": return {"name": label, "ok": False, "detail": f"The address {host} does not exist. Check the spelling of the domain."}
    return {"name": label, "ok": False, "detail": f"{host} points to a private network address, so it cannot be a public website or server."}


def check_wordpress(base, user, pw):
    steps = []; secrets = [user, pw]; base = _norm_base(base)
    if not base: return {"ok": False, "summary": "That website address does not look right.", "steps": [], "fix": "Type the address like https://www.example.com"}
    bad = _public_or_step(urlparse(base).hostname, "Website address")
    if bad: return {"ok": False, "summary": bad["detail"], "steps": [bad], "fix": "Check the domain name."}
    try:
        r = requests.get(base + "/wp-json/", timeout=TIMEOUT, headers={"User-Agent": "SEO-Agent-Check"}, allow_redirects=True)
        if r.status_code >= 400: raise RuntimeError(f"HTTP {r.status_code}")
        steps.append({"name": "Website reachable", "ok": True, "detail": "The site answered."})
    except requests.exceptions.SSLError:
        return {"ok": False, "summary": "The website's security certificate (https) is not valid.", "steps": [{"name": "Website reachable", "ok": False, "detail": "Certificate problem."}], "fix": "Ask your host to fix the SSL certificate."}
    except requests.exceptions.RequestException:
        return {"ok": False, "summary": "We could not open the website.", "steps": [{"name": "Website reachable", "ok": False, "detail": "No answer, or it did not look like WordPress."}], "fix": "Check the address, and that the site is online and is a WordPress site."}
    except RuntimeError as e:
        return {"ok": False, "summary": "The website answered, but not like a WordPress site.", "steps": [{"name": "Website reachable", "ok": False, "detail": scrub(e, secrets)}], "fix": "Check it is a WordPress site and that its REST API is not switched off by a security plugin."}
    if not (user and pw):
        return {"ok": False, "summary": "Enter the WordPress user name and application password.", "steps": steps, "fix": "In WordPress: Users, Profile, Application Passwords."}
    try:
        r = requests.get(base + "/wp-json/seo-agent/v1/ping", auth=(user, pw), timeout=TIMEOUT, headers={"User-Agent": "SEO-Agent-Check"})
    except requests.exceptions.RequestException:
        steps.append({"name": "Log in", "ok": False, "detail": "The connection dropped."})
        return {"ok": False, "summary": "The site opened but the login check did not finish.", "steps": steps, "fix": "Try again in a minute."}
    if r.status_code == 200:
        steps.append({"name": "Plugin and login", "ok": True, "detail": "Logged in and the SEO Agent Bridge plugin is active."})
        return {"ok": True, "summary": "Connected. The agent can work on this WordPress site.", "steps": steps, "fix": ""}
    if r.status_code in (401, 403):
        steps.append({"name": "Plugin and login", "ok": False, "detail": "WordPress refused this user name or password."})
        return {"ok": False, "summary": "WordPress did not accept that user name and application password.", "steps": steps,
                "fix": "Create a new Application Password for that user (not the normal login password) and paste it here. The user must be an Administrator or Editor."}
    if r.status_code == 404:
        steps.append({"name": "Plugin and login", "ok": False, "detail": "The SEO Agent Bridge plugin is not installed or not active."})
        return {"ok": False, "summary": "The site is reachable, but the SEO Agent Bridge plugin is missing.", "steps": steps,
                "fix": "Install and activate the SEO Agent Bridge plugin in WordPress (Plugins, Add New, Upload), then test again."}
    steps.append({"name": "Plugin and login", "ok": False, "detail": f"Unexpected answer ({r.status_code})."})
    return {"ok": False, "summary": "The site gave an unexpected answer.", "steps": steps, "fix": "Try again; if it keeps happening, ask your host whether a firewall blocks the check."}


def check_ftp(proto, host, user, pw, port=None, root="public_html", blog_path="blog"):
    proto = (proto or "ftp").lower(); host = (host or "").strip(); secrets = [user, pw]
    if not (host and user and pw): return {"ok": False, "summary": "Enter the server name, user name and password.", "steps": [], "fix": "These are in your hosting control panel under FTP accounts."}
    if "/" in host or " " in host: return {"ok": False, "summary": "The server name should be just a name like ftp.example.com.", "steps": [], "fix": "Remove http:// and any folder."}
    bad = _public_or_step(host, "Server")
    if bad: return {"ok": False, "summary": bad["detail"], "steps": [bad], "fix": "Use the FTP server name from your host."}
    steps = []
    try:
        if proto == "sftp":
            import paramiko
            t = paramiko.Transport((host, int(port or 22))); t.banner_timeout = TIMEOUT; t.connect(username=user, password=pw)
            c = paramiko.SFTPClient.from_transport(t); steps.append({"name": "Log in", "ok": True, "detail": "Logged in."})
            ls = lambda p: c.listdir(p); close = lambda: (c.close(), t.close())
        else:
            import ftplib
            c = (ftplib.FTP_TLS if proto == "ftps" else ftplib.FTP)(); c.connect(host, int(port or 21), timeout=TIMEOUT); c.login(user, pw)
            if proto == "ftps": c.prot_p()
            steps.append({"name": "Log in", "ok": True, "detail": "Logged in."})
            ls = lambda p: c.nlst(p); close = c.quit
    except Exception as e:
        n = type(e).__name__; m = str(e).lower()
        if "530" in m or "auth" in n.lower() or "authentication" in m or "login" in m:
            s, f = "The server did not accept that user name and password.", "Check them in your hosting panel (FTP accounts). Passwords are case sensitive."
        elif isinstance(e, (socket.timeout, TimeoutError)) or "timed out" in m:
            s, f = "The server did not answer in time.", "Check the server name and port. Some hosts only allow FTP from certain addresses; ask them to allow this one."
        elif isinstance(e, socket.gaierror) or "name or service" in m:
            s, f = "That server name does not exist.", "Copy the FTP server name again from your hosting panel."
        elif "refused" in m:
            s, f = "The server refused the connection.", "Check the port and the type (FTP, FTPS or SFTP). Many hosts need SFTP on port 22."
        elif "tls" in m or "ssl" in m or "530 " in m:
            s, f = "The secure connection could not be set up.", "Try the other type (FTPS or SFTP) or plain FTP if your host only supports it."
        else:
            s, f = "Could not connect to the server.", "Check the server name, type (FTP/FTPS/SFTP) and port."
        return {"ok": False, "summary": s, "steps": steps + [{"name": "Log in", "ok": False, "detail": s}], "fix": f}
    try:
        base = "/" + (root if root is not None else "public_html").strip("/")
        try: ls(base if base != "/" else "/"); steps.append({"name": "Website folder", "ok": True, "detail": f"Found the folder {base}."})
        except Exception:
            return {"ok": False, "summary": f"Logged in, but the website folder {base} was not found.", "steps": steps + [{"name": "Website folder", "ok": False, "detail": "Not found."}],
                    "fix": "Change the website folder (often public_html, www or htdocs). If the login already opens inside the website folder, leave it empty."}
        bp = (base.rstrip("/") + "/" + (blog_path or "blog").strip("/"))
        try: ls(bp); steps.append({"name": "Blog folder", "ok": True, "detail": f"Found the blog folder {bp}."})
        except Exception: steps.append({"name": "Blog folder", "ok": True, "detail": "The blog folder does not exist yet. It will be created when the first post is published."})
    finally:
        try: close()
        except Exception: pass
    return {"ok": True, "summary": "Connected. The agent can reach the website files.", "steps": steps, "fix": ""}


def check_cms(cms, key, sec, domain=None, site=None):
    """Shopify, Ghost, Webflow or a webhook: reads only, nothing is changed or sent. site: use the saved keys of this site (only for the address they were saved for)."""
    from .cms import CMS
    from .failure_reasons import explain_full
    try: steps = CMS(site).check() if site else CMS({"id": "check", "domain": domain, "cms": cms}, key or "", sec or "").check() if key or sec else None
    except Exception as e:
        r = explain_full(e); text = scrub(e, [key, sec]) if isinstance(e, RuntimeError) else "Unexpected answer."
        return {"ok": False, "summary": r["plain"], "steps": [{"name": "Connection", "ok": False, "detail": text}], "fix": r["fix"].replace(" Then press Retry.", "").replace(", then press Retry.", ".")}
    if steps is None: return {"ok": False, "summary": "Enter the key of the platform.", "steps": [], "fix": "Add the key under Connections."}
    return {"ok": True, "summary": "Connected. Approved posts can go to this website.", "steps": [{"name": n, "ok": True, "detail": d} for n, d in steps], "fix": ""}


def check_template(url):
    if not url: return None
    u = url.strip(); p = urlparse(u)
    if p.scheme not in ("http", "https") or not p.hostname: return {"name": "Template page", "ok": False, "detail": "The template address should start with https://"}
    bad = _public_or_step(p.hostname, "Template page")
    if bad: return bad
    try:
        r = requests.get(u, timeout=TIMEOUT, headers={"User-Agent": "SEO-Agent-Check"})
        if r.status_code == 200 and "<html" in r.text[:5000].lower(): return {"name": "Template page", "ok": True, "detail": "The template page opens."}
        return {"name": "Template page", "ok": False, "detail": f"The template page did not open normally (answer {r.status_code})."}
    except requests.exceptions.RequestException:
        return {"name": "Template page", "ok": False, "detail": "The template page could not be opened."}


def check(cfg):
    """cfg: type 'cms' with cms (the saved settings), cms_key, cms_secret, domain; or type 'wordpress'|'html'|'php', base, wp_user, wp_app_password | ftp_protocol, ftp_host, ftp_user, ftp_password, ftp_port, ftp_root, blog_path, template_url."""
    t = (cfg.get("type") or "wordpress").lower()
    if t == "wordpress": r = check_wordpress(cfg.get("base"), cfg.get("wp_user"), cfg.get("wp_app_password"))
    elif t == "cms": r = check_cms(cfg.get("cms"), cfg.get("cms_key"), cfg.get("cms_secret"), cfg.get("domain"), cfg.get("site"))
    else: r = check_ftp(cfg.get("ftp_protocol"), cfg.get("ftp_host"), cfg.get("ftp_user"), cfg.get("ftp_password"), cfg.get("ftp_port"), cfg.get("ftp_root", "public_html"), cfg.get("blog_path"))
    tp = check_template(cfg.get("template_url")) if t not in ("wordpress", "cms") else None
    if tp:
        r["steps"].append(tp)
        if not tp["ok"]: r["ok"] = False; r["summary"] += " The template page needs attention."; r["fix"] = (r.get("fix") or "") + " Check the template page address."
    vals = [cfg.get(k) for k in ("wp_user", "wp_app_password", "ftp_user", "ftp_password", "cms_key", "cms_secret")]
    for s in r["steps"]: s["detail"] = scrub(s["detail"], vals)
    r["summary"] = scrub(r["summary"], vals); r["fix"] = scrub(r.get("fix", ""), vals)
    return r


def main(argv):
    from . import vault, run
    if len(argv) != 1: print(__doc__); return 2
    site = run.sites().get(argv[0])
    if not site: print("Unknown site."); return 1
    def v(k): return vault.from_vault(f"{(site.get('secrets_prefix') or site['id'].upper())}_{k.upper()}")
    typ = site.get("type", "wordpress"); cfg = {"type": typ if typ in ("wordpress", "cms") else "html", "cms": site.get("cms"), "domain": site.get("domain"), "base": site.get("wp_base"), "ftp_protocol": site.get("ftp_protocol"),
           "ftp_port": site.get("ftp_port"), "ftp_root": site.get("ftp_root", "public_html"), "blog_path": site.get("blog_path"), "template_url": site.get("template_url"),
           **({"site": site} if typ == "cms" else {}), **{k: v(k) for k in vault.KINDS if k not in ("citestream_key", "gmb_key")}}
    r = check(cfg); print(r["summary"]); [print(" -", s["name"] + ":", s["detail"]) for s in r["steps"]]
    if r["fix"]: print("What to do:", r["fix"])
    return 0 if r["ok"] else 1


if __name__ == "__main__": sys.exit(main(sys.argv[1:]))
