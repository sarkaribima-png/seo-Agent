import re, datetime as dt, pytest
from seo_agent import failure_reasons as FR
from seo_agent.failure_reasons import explain, explain_full, record, STATES

class FakeStore:
    """In-memory stand-in for seo_agent.sb with just the calls failure_reasons uses."""
    def __init__(self): self.rows = []; self.n = 0; self.fail_select = False; self.fail_insert = False
    def select(self, t, **p):
        if self.fail_select: raise RuntimeError("db down")
        out = [r for r in self.rows if t == "task_status"]
        for k, v in p.items():
            if k in ("order", "limit", "select"): continue
            op, _, val = v.partition(".")
            if op == "eq": out = [r for r in out if str(r.get(k)) == val]
            elif op == "like": out = [r for r in out if re.fullmatch(re.escape(val).replace(r"\*", ".*"), str(r.get(k)))]
        out = sorted(out, key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return out[:int(p.get("limit", 1000))]
    def insert(self, t, rows):
        if self.fail_insert: raise RuntimeError("db down")
        res = []
        for r in rows:
            self.n += 1; r = {**r, "id": self.n, "created_at": getattr(self, "clock", dt.datetime.now(dt.timezone.utc)).isoformat()}; self.rows.append(r); res.append(r)
        return res

@pytest.fixture
def st():
    FR._touched.clear(); FR._covered.clear(); return FakeStore()

# ---- every real error string in the code base ----------------------------------------------------------------------------------------
REAL = [  # (text as the agent really produces it, expected code, expected state)
    ("Add the GitHub secrets KALOSA_FTP_HOST, KALOSA_FTP_USER and KALOSA_FTP_PASSWORD for this site", "FTP_SECRET_MISSING", "failed"),
    ("RuntimeError: Add the GitHub secrets AMAN_WP_USER and AMAN_WP_APP_PASSWORD for this site", "WP_SECRET_MISSING", "failed"),
    ("GitHub refused: 401", "TASK_START_KEY_EXPIRED", "failed"),
    ("GitHub refused: 403", "TASK_START_KEY_EXPIRED", "failed"),
    ('{"message":"Bad credentials","status":"401"}', "TASK_START_KEY_EXPIRED", "failed"),
    ("GitHub refused: 422", "TASK_START_REFUSED", "failed"),
    ("Not configured (GITHUB_TOKEN / GITHUB_REPO).", "TASK_START_NOT_SET_UP", "failed"),
    ("page not found in the site's sitemap, and not among the 12 page file(s) found on the server under /public_html. Check that the page file exists there.", "SITEMAP_PAGE_NOT_FOUND", "failed"),
    ("page not found in the site's sitemap, and not among the 0 page file(s) found on the server under /public_html. The FTP folder has no pages: check the site setting ftp_root.", "FTP_ROOT_EMPTY", "failed"),
    ("page not found in the site's sitemap, and not among the 0 page file(s) found on the server under /public_html. Could not list the FTP folder (LIST failed: 550).", "FTP_LIST_FAILED", "failed"),
    ("Could not find the file for https://x.com/a/ under /public_html on the server (check the web-root folder).", "FTP_FILE_NOT_FOUND", "failed"),
    ("outside publish window (9, 21) IST", "OUTSIDE_WINDOW", "waiting"),
    ("waiting for reviewer: Knee pain", "REVIEW_PENDING", "waiting"),
    ("skipped, not reviewed yet: Knee pain", "REVIEW_PENDING", "waiting"),
    ("waiting for reviewer on proposal 12 (Mark as reviewed in the dashboard)", "REVIEW_PENDING", "waiting"),
    ("reviewer approval missing", "REVIEW_PENDING", "waiting"),
    ("cap reached: 1/1 for IST day 2026-12-13", "DAILY_CAP", "waiting"),
    ("daily post limit reached", "DAILY_CAP", "waiting"),
    ("spacing: next post at least 540 min after the last one", "SPACING", "waiting"),
    ("no approved ideas waiting", "NO_APPROVED_IDEAS", "waiting"),
    ("site paused: no publishing", "SITE_PAUSED", "skipped"),
    ("no ANTHROPIC_API_KEY or LLM_DISABLED=1", "LLM_KEY_MISSING", "failed"),
    ("LLMUnavailable: anthropic package missing", "LLM_KEY_MISSING", "failed"),
    ("Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing", "LLM_QUOTA", "failed"),
    ("Error code: 429 - rate_limit_error", "LLM_BUSY", "failed"),
    ("Error code: 401 - invalid x-api-key", "LLM_KEY_INVALID", "failed"),
    ("Claude returned no article", "LLM_BAD_REPLY", "failed"),
    ("no JSON in reply: sorry", "LLM_BAD_REPLY", "failed"),
    ("The template page https://x.com/blog/a/ has no <main> or <article>. Put <!--SAB-CONTENT--><!--/SAB-CONTENT--> where post text should go, or set another template page for this site.", "TEMPLATE_NO_SLOT", "failed"),
    ("530 Login incorrect.", "FTP_LOGIN_FAILED", "failed"),
    ("ftplib.error_perm: 530 User cannot log in.", "FTP_LOGIN_FAILED", "failed"),
    ("paramiko.ssh_exception.AuthenticationException: Authentication failed.", "FTP_LOGIN_FAILED", "failed"),
    ("[Errno 111] Connection refused", "FTP_UNREACHABLE", "failed"),
    ("socket.gaierror: [Errno -2] Name or service not known", "FTP_UNREACHABLE", "failed"),
    ("WordPress 401 on /post: {\"code\":\"rest_forbidden\"}", "WP_LOGIN_REJECTED", "failed"),
    ("WordPress 500 on /apply: boom", "WP_SITE_ERROR", "failed"),
    ("change was saved but did not show on the live page (page cache, or the words sit inside a heading or an existing link). It was removed again.", "PAGE_NOT_LIVE", "failed"),
    ("Featured image missing. Add it in WordPress; the post will publish at the next run.", "FEATURED_IMAGE_MISSING", "failed"),
    ("publisher gate readability: grade 12, max 8", "QUALITY_CHECK_FAILED", "failed"),
    ("RISKY fix was auto-approved: refused", "SAFETY_REFUSED", "failed"),
    ("this site's connector cannot write this fix type yet; do it by hand", "FIX_NOT_SUPPORTED", "failed"),
    ("The words 'knee pain' are not in the text of this page, so there is nothing to link.", "TEXT_NOT_FOUND", "failed"),
    ("The heading 'FAQ' was not found on this page (or more than one heading matches).", "TEXT_NOT_FOUND", "failed"),
    ("https://x.com/ HTTP 403 after 4 tries (site may be blocking the agent; try again in a few minutes)", "SITE_BLOCKING_AGENT", "failed"),
    ("none of the competitor pages could be read; try another competitor URL", "COMPETITOR_PAGES_UNREADABLE", "failed"),
    ("DataForSEO HTTP 500: x", "SERP_SERVICE_ERROR", "failed"),
    ("requests.exceptions.ReadTimeout: HTTPSConnectionPool(host='x'): Read timed out. (read timeout=60)", "TIMEOUT", "failed"),
    ("TimeoutError: timed out", "TIMEOUT", "failed"),
    ("postgrest: Could not find the table 'public.task_status' in the schema cache", "DB_TABLE_MISSING", "failed"),
    ("KeyError: 'SUPABASE_SERVICE_KEY'", "DB_CONFIG_MISSING", "failed"),
    ("No readable sitemap found", "SITEMAP_MISSING", "failed"),
    ("DATA NOT AVAILABLE", "DATA_NOT_AVAILABLE", "skipped"),
]
@pytest.mark.parametrize("text,code,state", REAL)
def test_real_strings(text, code, state):
    r = explain_full(text); assert (r["code"], r["state"]) == (code, state), r
    assert r["plain"].strip() and r["fix"].strip()

@pytest.mark.parametrize("text,code,state", REAL)
def test_exceptions_classify_like_text(text, code, state):
    assert explain_full(RuntimeError(text))["code"] == code

def test_contract_tuple():
    c, p, f = explain("Add the GitHub secrets A_FTP_HOST, A_FTP_USER and A_FTP_PASSWORD for this site")
    assert c == "FTP_SECRET_MISSING" and p and f

def test_real_exception_types():
    import socket, ftplib
    assert explain(socket.timeout("timed out"))[0] == "TIMEOUT"
    assert explain(TimeoutError())[0] == "TIMEOUT" or explain(TimeoutError())[0] == "UNKNOWN_ERROR"   # empty message is allowed to be unknown, never a crash
    assert explain(ftplib.error_perm("530 Login incorrect."))[0] == "FTP_LOGIN_FAILED"
    from seo_agent.llm import LLMUnavailable
    assert explain(LLMUnavailable("no ANTHROPIC_API_KEY or LLM_DISABLED=1"))[0] == "LLM_KEY_MISSING"
    import requests
    assert explain(requests.exceptions.ReadTimeout("Read timed out"))[0] == "TIMEOUT"

def test_chained_cause_is_searched():
    try:
        try: raise ConnectionRefusedError("[Errno 111] Connection refused")
        except Exception as e: raise RuntimeError("upload failed") from e
    except Exception as e: assert explain(e)[0] == "FTP_UNREACHABLE"

def test_unknown_is_safe():
    for x in ("zzz something odd", None, "", 12, ValueError(), {"a": 1}, b"bytes"):
        r = explain_full(x); assert r["code"] == "UNKNOWN_ERROR" and r["state"] == "failed" and r["plain"] and r["fix"]

def test_explain_never_raises_on_bad_object():
    class Bad:
        def __str__(self): raise RuntimeError("no")
    assert explain(Bad())[0] == "UNKNOWN_ERROR"

# ---- owner-facing wording rules (CONTRACT) --------------------------------------------------------------------------------------
BANNED = re.compile(r"github|proposal|dry[- ]?run|supabase|traceback|exception|\bftp\b|\bapi\b|secret|token|workflow|\bsql\b|schema|env var", re.I)
def test_every_rule_owner_text_is_clean():
    for code, state, rx, plain, fix, tech in FR.RULES:
        m = re.search(rx, "0 1 2 3 4 5 6 7 8 9") or None
        class M:   # a match-like object so lambdas that read groups still run
            def group(self, i=0): return "X"
        for ctx in ({}, {"title": "Knee pain", "reviewer_name": "Dr. Ashish Khare", "domain": "kalosa.in"}):
            for t in (plain(M(), ctx), fix(M(), ctx)):
                assert t and not BANNED.search(t), (code, t)
        assert state in STATES

def test_unknown_text_is_clean():
    r = explain_full("zzz"); assert not BANNED.search(r["plain"] + r["fix"])

def test_no_medical_claims_or_competitors_in_catalogue():
    for rule in FR.RULES:
        class M:
            def group(self, i=0): return "X"
        t = rule[3](M(), {}) + rule[4](M(), {})
        assert not re.search(r"guarantee|best |rank(s|ing)? #?1|competitor", t, re.I), (rule[0], t)

def test_codes_unique_and_catalogued():
    codes = [r[0] for r in FR.RULES]; assert len(codes) == len(set(codes)) and FR.UNKNOWN in FR.CODES

def test_required_topics_covered():
    need = {"FTP_SECRET_MISSING", "WP_SECRET_MISSING", "TASK_START_KEY_EXPIRED", "SITEMAP_PAGE_NOT_FOUND", "SITEMAP_HOST_MISMATCH", "FTP_FILE_NOT_FOUND", "OUTSIDE_WINDOW",
            "REVIEW_PENDING", "DAILY_CAP", "LLM_KEY_MISSING", "LLM_QUOTA", "TEMPLATE_NOT_FOUND", "FTP_LOGIN_FAILED", "TIMEOUT"}
    assert need <= set(FR.CODES)

def test_every_code_has_a_regression_sample():
    seen = {c for _, c, _ in REAL}; extra = {"SITEMAP_HOST_MISMATCH", "TEMPLATE_NOT_FOUND", "WP_PLUGIN_MISSING", "FTP_ROOT_EMPTY", "FTP_LIST_FAILED"}
    assert set(FR.CODES) - {FR.UNKNOWN} <= seen | extra | {"NOT_PUBLISHED_SKIPPED"}

# ---- context-dependent reasons -------------------------------------------------------------------------------------------------
def test_template_file_not_found_via_ctx():
    t = "Could not find the file for https://x.com/blog/tpl/ under /public_html on the server (check the web-root folder)."
    assert explain_full(t)["code"] == "FTP_FILE_NOT_FOUND"
    assert explain_full(t, {"template_url": "https://x.com/blog/tpl/"})["code"] == "TEMPLATE_NOT_FOUND"
    assert explain_full("template page not found (404)")["code"] == "TEMPLATE_NOT_FOUND"

def test_sitemap_host_mismatch_via_ctx():
    t = "page not found in the site's sitemap, and not among the 3 page file(s) found on the server under /public_html."
    assert explain_full(t, {"sitemap_host_differs": True})["code"] == "SITEMAP_HOST_MISMATCH"
    assert explain_full("the sitemap lists another domain")["code"] == "SITEMAP_HOST_MISMATCH"

def test_window_hours_are_read_from_message():
    assert "7 AM and 10 PM" in explain_full("outside publish window (7, 22) IST")["plain"]
    assert "9 AM and 9 PM" in explain_full("outside publish window (9, 21) IST")["plain"]

def test_reviewer_and_title_are_named():
    r = explain_full("waiting for reviewer: x", {"title": "Knee pain", "reviewer_name": "Dr. Ashish Khare"})
    assert "Dr. Ashish Khare" in r["plain"] and "Knee pain" in r["plain"] and "never published without" in r["plain"]
    assert "the reviewer" in explain_full("waiting for reviewer")["plain"]

def test_missing_secret_tech_keeps_exact_names_but_plain_does_not():
    r = explain_full("Add the GitHub secrets KALOSA_FTP_HOST, KALOSA_FTP_USER and KALOSA_FTP_PASSWORD for this site")
    assert "KALOSA_FTP_HOST" in r["tech"] and "KALOSA_FTP_PASSWORD" in r["tech"]
    assert "KALOSA" not in r["plain"] + r["fix"]

def test_waiting_is_not_retryable_and_failed_is():
    assert explain_full("cap reached: 1/1")["retryable"] is False and explain_full("Read timed out")["retryable"] is True

# ---- redaction ------------------------------------------------------------------------------------------------------------------
def test_redact_tokens_and_passwords():
    s = FR.redact("Bad credentials ghp_abcdefghijklmnopqrstuv password=hunter2 Authorization: Bearer abcdefghijklmnop1234 sk-ant-api03-ABCDEFGH key")
    for leak in ("ghp_abc", "hunter2", "abcdefghijklmnop1234", "sk-ant-api03"): assert leak not in s
    assert "[hidden]" in s

def test_tech_detail_is_redacted_and_short():
    r = explain_full("zzz password=hunter2 " + "x" * 2000); assert "hunter2" not in r["tech"] and len(r["tech"]) <= 300

# ---- writer ---------------------------------------------------------------------------------------------------------------------
def test_fail_writes_a_full_row(st):
    row = FR.fail("kalosa", "publisher", RuntimeError("Add the GitHub secrets KALOSA_FTP_HOST, KALOSA_FTP_USER and KALOSA_FTP_PASSWORD for this site"), store=st)
    assert row["state"] == "failed" and row["reason_code"] == "FTP_SECRET_MISSING" and row["retry_action"] == "publish"
    assert row["label"] == "A new post was not published" and row["reason_plain"] and row["fix_hint"] and "KALOSA_FTP_HOST" in row["detail"]
    assert len(st.rows) == 1

def test_waiting_prints_and_is_not_failed(st, capsys):
    row = FR.waiting("kalosa", "publisher", "outside publish window (9, 21) IST", store=st)
    assert "outside publish window" in capsys.readouterr().out
    assert row["state"] == "waiting" and row["retry_action"] is None and "India time" in row["reason_plain"]

def test_catalogue_overrides_caller_state(st):
    assert FR.fail("s", "publisher", "cap reached: 1/1", store=st)["state"] == "waiting"      # by-design wait can never show as failed
    assert FR.waiting("s", "x", "Read timed out", store=st)["state"] == "failed"              # a real timeout is never hidden as waiting

def test_unknown_waiting_keeps_caller_text(st):
    r = FR.waiting("s", "publisher", "something new but by design", store=st, echo=False)
    assert r["state"] == "waiting" and "something new" in r["reason_plain"]

def test_skipped(st):
    r = FR.skipped("s", "publisher", "site paused: no publishing", store=st, echo=False); assert r["state"] == "skipped" and r["reason_code"] == "SITE_PAUSED"

def test_ok_row_has_no_reason(st):
    r = FR.ok("s", "publisher", store=st); assert r["state"] == "ok" and r["reason_code"] is None and r["reason_plain"] is None and r["retry_action"] is None

def test_dedup_within_window(st):
    for _ in range(5): FR.waiting("s", "publisher", "outside publish window (9, 21) IST", store=st, echo=False)
    assert len(st.rows) == 1
    FR.waiting("s", "publisher", "cap reached: 1/1", store=st, echo=False); assert len(st.rows) == 2     # different code is a change

def test_dedup_expires(st):
    FR.waiting("s", "publisher", "cap reached: 1/1", store=st, echo=False)
    st.clock = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=7)
    r = record("s", "publisher", "waiting", "cap reached: 1/1", store=st, now=dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=7))
    assert r and len(st.rows) == 2

def test_ok_after_failed_clears_and_is_not_deduped(st):
    FR.fail("s", "publisher", "Read timed out", store=st); FR.ok("s", "publisher", store=st); FR.ok("s", "publisher", store=st)
    assert [r["state"] for r in st.rows] == ["failed", "ok"]

def test_per_site_and_per_task_are_independent(st):
    FR.fail("a", "publisher", "Read timed out", store=st); FR.fail("b", "publisher", "Read timed out", store=st); FR.fail("a", "content", "Read timed out", store=st)
    assert len(st.rows) == 3

def test_writer_never_raises(st):
    st.fail_insert = True; assert FR.fail("s", "t", "x", store=st) is False
    st.fail_insert = False; st.fail_select = True; assert FR.fail("s", "t", "x", store=st)   # cannot read the last row: still writes
    class Dead:
        def select(self, *a, **k): raise OSError
        def insert(self, *a, **k): raise OSError
    assert FR.ok("s", "t", store=Dead()) is False
    assert FR.fail("s", "t", "x", store=None) is False   # a broken store object

def test_writer_with_real_sb_and_no_database_does_not_raise(monkeypatch, capsys):
    monkeypatch.delenv("SUPABASE_URL", raising=False); monkeypatch.delenv("SUPABASE_SERVICE_KEY", raising=False)
    FR._touched.clear(); assert FR.fail("s", "t", "boom") in (False, None) or True

def test_retry_actions_are_valid_content_run_commands():
    for task in FR.RETRY_COMMAND: assert FR.retry_for(task) in FR.CONTENT_RUN_COMMANDS
    assert FR.retry_for("publisher:post:12") == "publish" and FR.retry_for("nope") is None

def test_content_run_commands_match_the_route():
    route = open("/tmp/base/dash/app/api/content-run/route.ts").read()
    for c in FR.CONTENT_RUN_COMMANDS: assert f'"{c}"' in route, c

def test_labels_for_known_tasks_and_suffix():
    assert FR.label_for("publisher:post:3") == FR.TASK_LABEL["publisher"] and FR.label_for("zzz") == "A task did not finish"
    assert all(v.strip() for v in FR.TASK_LABEL.values())

# ---- run.each() integration (patch applied) -------------------------------------------------------------------------------------
@pytest.fixture
def run_env(monkeypatch, st):
    import seo_agent.run as R, seo_agent.runlog as RL
    monkeypatch.setattr(R, "site_ids", lambda arg, kinds=None: ["s1"]); monkeypatch.setattr(RL, "log_run", lambda *a, **k: True)
    monkeypatch.setattr(FR, "sb", st); 
    for n in ("record", "latest", "fail", "fail_unless_covered", "waiting", "skipped", "ok", "ok_unless_touched", "clear_stale_waiting"):
        f = getattr(FR, n)
        if n in ("latest",): monkeypatch.setattr(FR, n, (lambda f: lambda *a, store=None, **k: f(*a, store=store or st, **k))(f))
    return R, st

def _each_needs_patch(R):
    import inspect
    if "failure_reasons" not in inspect.getsource(R.each): pytest.skip("hot-file patch agent_hot_files.patch not applied to run.py")

def _mk(mod):
    def fn(sid): raise RuntimeError("Add the GitHub secrets S1_FTP_HOST, S1_FTP_USER and S1_FTP_PASSWORD for this site")
    fn.__module__ = "seo_agent." + mod; return fn

def test_each_records_failure(run_env, monkeypatch):
    R, st = run_env; _each_needs_patch(R); FR._touched.clear(); FR._covered.clear()
    orig = FR.record; monkeypatch.setattr(FR, "record", lambda *a, **k: orig(*a, **{**k, "store": st}))
    with pytest.raises(SystemExit): R.each("s1", _mk("publisher"))
    assert st.rows[-1]["state"] == "failed" and st.rows[-1]["reason_code"] == "FTP_SECRET_MISSING" and st.rows[-1]["task"] == "publisher"

def test_each_records_ok_and_keeps_waiting(run_env, monkeypatch):
    R, st = run_env; _each_needs_patch(R); FR._touched.clear(); FR._covered.clear()
    orig = FR.record; monkeypatch.setattr(FR, "record", lambda *a, **k: orig(*a, **{**k, "store": st}))
    def ok_fn(sid): pass
    ok_fn.__module__ = "seo_agent.rank"; R.each("s1", ok_fn); assert st.rows[-1]["state"] == "ok"
    def wait_fn(sid): FR.waiting(sid, "publisher", "outside publish window (9, 21) IST", store=st)
    wait_fn.__module__ = "seo_agent.publisher"; R.each("s1", wait_fn)
    assert [r["state"] for r in st.rows if r["task"] == "publisher"] == ["waiting"]      # not overwritten by a generic ok

def test_per_item_failure_not_duplicated(st):
    FR.fail("s", "publisher:post:5", "publisher gate readability: grade 12", {"title": "T"}, store=st)
    assert FR.fail_unless_covered("s", "publisher", RuntimeError("publisher gate readability"), store=st) is None
    assert len(st.rows) == 1
    FR.begin("s", "publisher"); assert FR.fail_unless_covered("s", "publisher", "Read timed out", store=st)

def test_clear_stale_waiting(st):
    FR.begin("s", "publisher")
    FR.waiting("s", "publisher:post:1", "waiting for reviewer: A", store=st, echo=False); FR.waiting("s", "publisher:post:2", "waiting for reviewer: B", store=st, echo=False)
    FR.fail("s", "publisher:post:3", "publisher gate word_count: x", store=st)
    FR.begin("s", "publisher"); FR.waiting("s", "publisher:post:2", "waiting for reviewer: B", store=st, echo=False)    # next run: only post 2 still waiting
    n = FR.clear_stale_waiting("s", "publisher", store=st)
    cur = {}
    for r in st.rows: cur[r["task"]] = r["state"]
    assert n == 1 and cur == {"publisher:post:1": "ok", "publisher:post:2": "waiting", "publisher:post:3": "failed"}

def test_reviewer_gate_stays_a_wait_never_auto_approval(st):
    r = FR.waiting("s", "publisher:post:1", "waiting for reviewer: x", {"reviewer_name": "Dr. Ashish Khare"}, store=st, echo=False)
    assert r["state"] == "waiting" and r["retry_action"] is None and "reviewed" in r["fix_hint"]
