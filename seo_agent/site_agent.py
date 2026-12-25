"""The website agent: undo -> apply what the owner approved -> scan -> suggest -> (safe ones, only where the owner allowed it) apply -> check live.
Run: python -m seo_agent.content agent <site_id|all>      and once a day before the writing.
Nothing changes a website without an approved proposal. Automatic approval is decided in technical_fixer.auto_ok() only (SAFE + High + tech_auto_safe, never medical).
Status for the dashboard: rows in task_status, task 'site_agent'. While it works: state 'waiting', reason_code SITE_AGENT_RUNNING, detail 'run <token>'. Every run ends with ok or failed.
env: AGENT_NEW (new suggestions per run, 20), AGENT_APPLY (changes per run, 40), AGENT_WAITING (no new suggestions while this many wait, 80), AGENT_ONPAGE (titles and picture texts per run, 8)"""
import datetime as dt, os, time
from . import sb, failure_reasons as FR, technical_fixer as TF

TASK, MINUTES, PAUSE = "site_agent", 40, 2
def num(k, d):
    try: return max(0, int(os.environ.get(k) or d))
    except ValueError: return d

def _row(site_id, token, state, text):
    r = FR.explain_full(text) if state != "ok" else {}
    return sb.insert("task_status", [{"site_id": site_id, "task": TASK, "label": FR.label_for(TASK) if state == "failed" else "Website agent", "state": state, "reason_code": r.get("code"), "reason_plain": r.get("plain") if state != "ok" else text,
                                      "fix_hint": r.get("fix"), "retry_action": FR.retry_for(TASK) if state == "failed" else None, "detail": f"run {token}" + (": " + str(r.get("tech"))[:300] if state == "failed" else "")}])[0]
def _busy(site_id, token, before=None):
    """Another run for this website that is still alive (it started before row `before`, when that is given)."""
    now, runs = dt.datetime.now(dt.timezone.utc), {}
    for r in sorted(sb.select("task_status", site_id=f"eq.{site_id}", task=f"eq.{TASK}", order="id.desc", limit="60"), key=lambda r: r["id"]):
        k = str(r.get("detail") or "").split(":")[0]
        if k.startswith("run "): runs.setdefault(k, [r["id"], None])[1] = r
    return any(k != f"run {token}" and (before is None or first < before) and last["state"] == "waiting" and now - dt.datetime.fromisoformat(str(last["created_at"]).replace("Z", "+00:00")) < dt.timedelta(minutes=MINUTES) for k, (first, last) in runs.items())
def _count(table, **p): return len(sb.select(table, select="id", limit="1000", **p))
def many(n, one, more=None): return f"{n} {one if n == 1 else more or one + 's'}"

def run(site_id):
    from . import run as R
    cfg = R.sites()[site_id]; row = R.ensure_site(cfg); site = {**cfg, **{k: v for k, v in row.items() if v not in (None, [], "")}, "id": site_id}
    if site.get("mode") == "paused": return FR.skipped(site_id, TASK, "site paused: the website agent did nothing")
    token = os.urandom(4).hex(); FR.handled(site_id, TASK)
    if _busy(site_id, token): return print("another run is working on this website")
    say = lambda t: (print(t), _row(site_id, token, "waiting", "site agent running: " + t))[1]
    mine = say("Getting ready.")["id"]; time.sleep(PAUSE)
    if _busy(site_id, token, mine): sb.update("task_status", {"id": mine}, {"state": "skipped", "reason_code": None, "reason_plain": None}); return print("another run is working on this website")
    try: text = _work(site_id, site, say, R)
    except BaseException as e: _row(site_id, token, "failed", e if isinstance(e, Exception) else "the run was cut off"); raise
    _row(site_id, token, "ok", text); print(text)

def _work(site_id, site, say, R):
    from . import tech_audit
    hosted = site.get("type") == "cms"; problems = []; w = None; start = dt.datetime.now(dt.timezone.utc)
    def part(name, fn):
        """One step that fails does not stop the others; at the end it is named."""
        try: return fn()
        except (Exception, SystemExit) as e: problems.append(e if isinstance(e, Exception) else RuntimeError(str(e))); print(f"{name} failed:", FR.redact(e, 200))
    if not hosted:
        from . import wp
        try: w = wp.client(site)
        except Exception as e: problems.append(e); print("no login for this website:", FR.redact(e, 200))      # the scan needs no login
    def changes():
        TF.apply_rollbacks(site_id, w); R.apply_rollbacks(site, w); TF.sync(site_id)
        TF.apply_all(site_id, site, w, limit=num("AGENT_APPLY", 40)); R.apply_approved(site, w); TF.sync(site_id)
    if w: say("Undoing and applying what you decided."); part("changes", changes)
    say("Reading your website and looking for problems."); scanned = part("scan", lambda: (tech_audit.run(site_id), True)[1])
    new = 0
    if scanned:
        waiting = _count("proposals", site_id=f"eq.{site_id}", status="eq.pending"); room = max(0, num("AGENT_WAITING", 80) - waiting); limit = min(num("AGENT_NEW", 20), room)
        if hosted: part("steps by hand", lambda: by_hand(site_id, num("AGENT_NEW", 20)))
        elif w and limit:
            say("Working out exact changes for you.")
            def suggest():
                made = TF.propose(site_id, site, w, limit)
                if num("AGENT_ONPAGE", 8): part("titles and pictures", lambda: onpage(site_id, site, R, min(num("AGENT_ONPAGE", 8), room)))
                if any(p and p["status"] == "approved" for _, p, _, _ in made): TF.apply_all(site_id, site, w, limit=num("AGENT_APPLY", 40)); TF.sync(site_id)
            part("suggestions", suggest); new = max(0, _count("proposals", site_id=f"eq.{site_id}", status="eq.pending") - waiting)
    if problems and (not scanned or not hosted): raise problems[0]          # the owner sees the first reason; everything that did work is kept
    since = start.isoformat(); done = len([p for p in sb.select("proposals", site_id=f"eq.{site_id}", status="eq.applied", select="id,applied_at", order="id.desc", limit="300") if str(p.get("applied_at") or "") >= since])
    left = _count("tech_issues", site_id=f"eq.{site_id}", status="eq.open")
    return f"Scan finished: {many(left, 'open problem')}, {many(new, 'new suggestion')} for you" + (f", {many(done, 'change')} made." if done else ".")

def onpage(site_id, site, R, limit):
    """Titles, descriptions and picture texts (written by Claude, always read by a person). Needs a page audit; a missing one is made first."""
    from . import llm, onpage as OP
    if not os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("LLM_DISABLED") == "1": return print("titles and picture texts skipped: no writing assistant")
    a = sb.select("page_audits", site_id=f"eq.{site_id}", select="audited_at", order="audited_at.desc", limit="1"); t = TF._ts(a[0].get("audited_at")) if a else None
    if not t or dt.datetime.now(dt.timezone.utc) - t > dt.timedelta(days=14): R.audit_all(site_id)
    OP.run(site_id, limit)

def by_hand(site_id, limit):
    """Hosted platforms (Shopify, Ghost, Webflow): the agent cannot edit pages there, so every problem comes with its steps."""
    rows, seen = [], set()
    for i in TF.select_issues(site_id):
        if (i["url"], i["code"]) in seen or len(rows) >= limit: continue
        seen.add((i["url"], i["code"])); rows += TF.fix_rows(site_id, [i], TF.manual_fix(i), None, (None, None))
    if rows: sb.insert("tech_fixes", rows)
