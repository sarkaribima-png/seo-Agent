"""Plain-English reasons for tasks that failed, are waiting, or were skipped on purpose  (schema_v34.sql: task_status).

    from .failure_reasons import explain
    code, plain, fix = explain(exc_or_text)            # contract helper; never raises

Three states:
  failed   something is broken and a person has to act (or retry)      -> dashboard "Needs attention"
  waiting  skipped BY DESIGN, it will run by itself later              -> dashboard "Waiting: <reason>"  (never shown as failed)
  skipped  intentionally not done, nothing to wait for (site paused)   -> counted quietly
Owner-facing text (plain, fix) never says GitHub, proposal, dry-run, secret, FTP or API. The exact technical hint
(for example "Add the GitHub secrets KALOSA_FTP_HOST ...") is kept in `tech` / task_status.detail, which the dashboard
only offers through "Copy details for my web helper".

Writers (never raise, never block the real work):
    fail(site, task, exc)  waiting(site, task, text)  skipped(site, task, text)  ok(site, task)  ok_unless_touched(site, task)
Every writer dedups: the hourly publisher does not add a new row while the latest row has the same state + code (within 6 hours)."""
import re, sys, datetime as dt
from . import sb

STATES = ("ok", "waiting", "failed", "skipped")
DEDUP_SECONDS = 6 * 3600
UNKNOWN = "UNKNOWN_ERROR"

# What did not happen, by task (task = module name used by run.each(), optionally ':suffix'). Shown as the card title.
TASK_LABEL = {
    "publisher": "A new post was not published", "content": "A new post was not written", "rank": "Ranking check did not finish",
    "track": "Keyword tracking did not finish", "watch": "Site watch did not finish", "serp": "Search results check did not finish",
    "postperf": "Post performance check did not finish", "onpage": "Page improvement ideas were not created", "briefs": "Writing briefs were not created",
    "keywords": "Keyword research did not finish", "tech_audit": "Website health check did not finish", "report": "The weekly report was not made",
    "orchestrator": "The weekly plan was not made", "technical_fixer": "Website fixes were not applied", "evaluator": "The performance review did not finish",
    "offpage": "Off-site tasks were not created", "strategist": "The strategy update did not finish", "run": "A daily check did not finish",
    "content_make": "Your posts were not prepared", "draft": "A written post needs changes", "pictures": "A post has no pictures",
    "site_agent": "The website agent did not finish",
    "content_plan": "The content plan was not built", "planner": "The content plan was not built", "autoblog": "Autoblog added no new topics",
}
# Dashboard Retry button -> existing /api/content-run command.
RETRY_COMMAND = {"site_agent": "agent", "content_make": "make", "publisher": "publisher", "content": "write", "rank": "rank", "track": "track", "watch": "watch", "serp": "serp", "postperf": "postperf",
                 "onpage": "onpage", "briefs": "briefs", "keywords": "keywords", "tech_audit": "tech", "report": "report", "orchestrator": "plan",
                 "technical_fixer": "fixer", "evaluator": "evaluate", "content_plan": "contentplan", "planner": "contentplan"}
CONTENT_RUN_COMMANDS = {"agent", "make", "write", "publish", "publisher", "rank", "track", "watch", "serp", "postperf", "onpage", "briefs", "keywords", "tech", "report", "plan", "fixer", "evaluate", "contentplan"}


def base_task(task): return str(task or "").split(":", 1)[0]
def real_task(task):
    """`python -m seo_agent.content` runs the file under the name '__main__', and run.each() passes that on. Turn it back into the module name, or the owner sees 'A task did not finish'."""
    if task != "__main__": return task
    spec = getattr(sys.modules.get("__main__"), "__spec__", None); return (getattr(spec, "name", None) or task).rsplit(".", 1)[-1]
def label_for(task): return TASK_LABEL.get(base_task(task), "A task did not finish")
def retry_for(task):
    c = RETRY_COMMAND.get(base_task(task)); return c if c in CONTENT_RUN_COMMANDS else None


# ---------- text helpers ----------
_SECRET = re.compile(r"(?i)(ghp_[A-Za-z0-9]{10,}|github_pat_[A-Za-z0-9_]{10,}|sk-ant-[A-Za-z0-9_-]{8,}|sk-[A-Za-z0-9]{16,}|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{10,}(?:\.[A-Za-z0-9_-]*)?"
                     r"|(?:password|passwd|pwd|token|api[_-]?key|secret|authorization)\s*[=:]\s*(?:bearer\s+)?\S+|bearer\s+[A-Za-z0-9._-]{12,})")
def redact(s, n=400):
    """Technical text safe to store: tokens and passwords removed, one line, shortened."""
    return re.sub(r"\s+", " ", _SECRET.sub("[hidden]", str(s or ""))).strip()[:n]

def _text(x):
    """Exception (with its causes) or text -> one searchable string."""
    if x is None: return ""
    if isinstance(x, BaseException):
        parts, e, seen = [], x, 0
        while e is not None and seen < 4:
            parts.append(f"{type(e).__name__}: {e}"); e = e.__cause__ or (None if e.__suppress_context__ else e.__context__); seen += 1      # "raise ... from None": the first text was left out on purpose
        return " | ".join(parts)
    return str(x)

def _site_word(ctx):
    d = (ctx or {}).get("domain") or (ctx or {}).get("site_id"); return f"for {d}" if d else "for this site"
def _hours(m):
    try: a, b = int(m.group(1)), int(m.group(2))
    except Exception: a, b = 9, 21
    f = lambda h: f"{(h % 12) or 12} {'AM' if h % 24 < 12 else 'PM'}"
    return f"{f(a)} and {f(b)} India time"
def _day(s):
    try: d = dt.date.fromisoformat(s); return f"{d.day} {d.strftime('%B %Y')}"
    except ValueError: return s
def _title(ctx, other="A post"): return f"“{ctx['title']}”" if (ctx or {}).get("title") else other


# ---------- the catalogue ----------
# Each rule: (code, state, regex, plain(m, ctx), fix(m, ctx), tech(m, text, ctx)).  First match wins, so specific rules come before general ones.
def _R(code, state, rx, plain, fix, tech=None): return (code, state, re.compile(rx, re.I | re.S), plain, fix, tech)
_const = lambda s: (lambda m, c: s)

RULES = [
    # --- one post or topic that stopped (these carry another reason inside, so they come first) ----------------------------------------
    _R("TOPIC_STOPPED", "failed", r"topic stopped after (\d+) tries: (.*)",
       lambda m, c: f"{_title(c, 'A topic')} could not be written after {m.group(1)} tries. Last problem: {explain_full(m.group(2), c)['plain']}" if not explain_full(m.group(2), c)["code"].startswith("SOURCE_") else f"{_title(c, 'A topic')} was not written. {explain_full(m.group(2), c)['plain']}", lambda m, c: explain_full(m.group(2), c)["fix"] if explain_full(m.group(2), c)["code"] != UNKNOWN else "Press Retry to try once more.",
       lambda m, t, c: redact(m.group(2), 300)),
    _R("RUN_CUT_OFF", "failed", r"the writing run was cut off",
       lambda m, c: "The writing stopped half-way (the run was cut off).", lambda m, c: "Press Retry to write it again.", None),
    _R("PREPARE_CUT_OFF", "failed", r"preparing the posts was cut off",
       lambda m, c: "Preparing your posts stopped half-way. Posts that were finished are kept.", lambda m, c: "Press Retry to prepare the rest.", None),
    _R("DRAFT_NEEDS_CHANGES", "failed", r"draft needs changes: (.*)",
       lambda m, c: f"{_title(c)} was written but did not pass our checks. {redact(m.group(1), 400)}", lambda m, c: "Open the post and choose Rewrite. A new version is written for you.",
       lambda m, t, c: redact(m.group(1), 300)),
    _R("POST_NO_PICTURES", "failed", r"written without pictures",
       lambda m, c: "The post was written without pictures" + (f": {_title(c)}." if (c or {}).get("title") else "."), lambda m, c: "You can publish it as it is. If you want pictures, choose Rewrite on the post.",
       lambda m, t, c: redact(t, 300)),
    _R("WP_DRAFT_MISSING", "failed", r"WordPress draft of this post is missing",
       lambda m, c: f"{_title(c)} could not go live because its draft no longer exists in WordPress.", lambda m, c: "Open the post and choose Rewrite. A new draft is made for you.", None),
    # --- the source page of an article the owner asked for --------------------------------------------------------------------------
    _R("SOURCE_YOUTUBE", "failed", r"YouTube address cannot be read here",
       lambda m, c: "A YouTube video cannot be used as a source page.", lambda m, c: "Open the video, copy its transcript, and start the article again with the transcript as source text.", None),
    _R("SOURCE_NOT_PUBLIC", "failed", r"source page address is not a public web page",
       lambda m, c: "The source address is not a public web page.", lambda m, c: "Start the article again with an address that anyone can open, or paste the text instead.", None),
    _R("SOURCE_NO_TEXT", "failed", r"source page has no readable text",
       lambda m, c: "The source page has no text that can be read.", lambda m, c: "Start the article again and paste the text instead of the address.", None),
    _R("SOURCE_UNREADABLE", "failed", r"The source page (?:could not be opened|did not answer|redirects too often)",
       lambda m, c: "The source page could not be opened.", lambda m, c: "Check that the address opens in your browser, then press Retry. You can also start the article again and paste the text.",
       lambda m, t, c: redact(t, 200)),
    # --- autoblog --------------------------------------------------------------------------------------------------------------------
    _R("AUTOBLOG_FULL", "waiting", r"(\d+) posts are waiting for you to read, so no new ones",
       lambda m, c: f"{m.group(1)} posts are waiting for you to read or are being written, so autoblog started no new ones.", lambda m, c: "Read and approve the posts that are ready. Autoblog goes on by itself after that."),
    _R("AUTOBLOG_KEYWORDS_USED", "waiting", r"every keyword in your autoblog list has been used",
       lambda m, c: "Every keyword in your autoblog list has been used.", lambda m, c: "Add more keywords to the list."),
    _R("AUTOBLOG_NO_NEWS", "waiting", r"nothing in the news feed fits",
       lambda m, c: "Nothing new in the news feed fits this website today.", lambda m, c: "Nothing to do. Autoblog looks again on its next day."),
    _R("AUTOBLOG_NO_OPPORTUNITY", "waiting", r"CiteStream has no new opportunity",
       lambda m, c: "CiteStream has no new idea for an article at the moment.", lambda m, c: "Nothing to do. Autoblog looks again on its next day."),
    _R("AUTOBLOG_NO_SOURCE", "failed", r"Choose where the autoblog topics come from",
       lambda m, c: "Autoblog does not know where to take its topics from.", lambda m, c: "Open the autoblog settings, choose where the topics come from and save.", None),
    _R("FEED_PROBLEM", "failed", r"The news feed (?:address|could not|did not|redirects|uses a format|is too large)",
       lambda m, c: "The news feed for autoblog could not be read.", lambda m, c: "Check the feed address in the autoblog settings. It must be a public RSS or Atom address.",
       lambda m, t, c: redact(t, 200)),
    _R("CITESTREAM_NOT_CONNECTED", "failed", r"CiteStream is not connected|CiteStream address must be|CiteStream does not know this brand",
       lambda m, c: "CiteStream is not connected correctly for this website.", lambda m, c: "Open Connections and check the CiteStream address, brand id and key.", lambda m, t, c: redact(t, 200)),
    _R("CITESTREAM_KEY_REFUSED", "failed", r"CiteStream refused the key",
       lambda m, c: "CiteStream refused the key.", lambda m, c: "Make a new key in CiteStream and save it under Connections.", None),
    _R("CITESTREAM_ERROR", "failed", r"CiteStream did not answer",
       lambda m, c: "CiteStream did not answer.", lambda m, c: "Check that CiteStream is online. Autoblog tries again at the next run.", lambda m, t, c: redact(t, 200)),
    # --- hosted platforms (Shopify, Ghost, Webflow, webhook) ---------------------------------------------------------------------------
    _R("KEY_ADDRESS_CHANGED", "failed", r"The address was changed\. Save the key again",
       lambda m, c: "The address was changed after the key was saved, so the key was not used.", lambda m, c: "Open Connections, check the address and save the key again. Then press Retry.", None),
    _R("CMS_NOT_SET_UP", "failed", r"Choose the platform of this website",
       lambda m, c: "We do not know yet which platform this website runs on.", lambda m, c: "Open Connections, choose the platform and save.", None),
    _R("CMS_KEY_MISSING", "failed", r"The (Shopify|Ghost|Webflow|Webhook) key of this website is missing",
       lambda m, c: f"The {m.group(1)} key was never added {_site_word(c)}.", lambda m, c: "Open Connections, add the key and press Test connection. Then press Retry.", None),
    _R("CMS_SHOP_OTHER_ORG", "failed", r"shop_not_permitted|Shopify gave no access",
       lambda m, c: "Shopify gave no access, because the app and the shop do not belong to the same Shopify organisation or the app is not installed.", lambda m, c: "Install the app in this shop, or make it in the organisation that owns the shop. Then save its details under Connections.", None),
    _R("CMS_PERMISSION_MISSING", "failed", r"(Shopify|Webflow) refused the key[^|]{0,20}: it needs permission",
       lambda m, c: f"The {m.group(1)} key is not allowed to read and write blog posts.", lambda m, c: f"Give the key permission to read and write blog content in {m.group(1)}, save it under Connections, then press Retry.", lambda m, t, c: redact(t, 200)),
    _R("CMS_KEY_REFUSED", "failed", r"(Shopify|Ghost|Webflow|Webhook) refused the key",
       lambda m, c: "The receiving service refused our message." if m.group(1).lower() == "webhook" else f"{m.group(1)} refused the key, so the post could not go live.",
       lambda m, c: "Check the address and the signing key under Connections, then press Retry." if m.group(1).lower() == "webhook" else f"Make a new key in {m.group(1)}, save it under Connections and press Test connection. Then press Retry.", lambda m, t, c: redact(t, 200)),
    _R("CMS_FIELD_MISSING", "failed", r"Webflow needs a value for: ([^|]*?)\. Make these",
       lambda m, c: f"Your Webflow collection has required fields that we cannot fill: {redact(m.group(1), 150)}.", lambda m, c: "Make these fields optional in Webflow, then press Retry.", None),
    _R("CMS_NO_TEXT_FIELD", "failed", r"Webflow collection has no rich text field",
       lambda m, c: "Your Webflow collection has no field for the article text.", lambda m, c: "Add a Rich Text field to the collection in Webflow, or choose the right field under Connections. Then press Retry.", None),
    _R("CMS_COLLECTION_NOT_FOUND", "failed", r"Webflow collection (?:id is missing|was not found)",
       lambda m, c: "The Webflow collection for your posts was not found.", lambda m, c: "Copy the collection id again from Webflow and save it under Connections. Then press Retry.", None),
    _R("CMS_BLOG_NOT_FOUND", "failed", r"blog was not found in the Shopify store",
       lambda m, c: "The blog for your posts was not found in the Shopify store.", lambda m, c: "Check the blog name under Connections, or make a blog in Shopify. Then press Retry.", None),
    _R("CMS_ADDRESS_TAKEN", "failed", r"(?:address /\S+|this address) is already used by another article there",
       lambda m, c: "Another article on your website already uses this address.", lambda m, c: "Rename or remove the other article on the platform, then press Retry.", lambda m, t, c: redact(t, 200)),
    _R("CMS_ADDRESS_WRONG", "failed", r"Shopify address must look like|(?:Ghost|Webflow|Webhook|Shopify) address (?:must|sends|pattern)|Ghost gave an answer we cannot read|Ghost answered with an error \(code 404\)",
       lambda m, c: "The platform address saved for this website is not right.", lambda m, c: "Open Connections, correct the address and press Test connection. Then press Retry.", lambda m, t, c: redact(t, 200)),
    _R("CMS_BUSY", "failed", r"(Shopify|Ghost|Webflow|Webhook) is busy",
       lambda m, c: "The platform of your website is very busy right now.", lambda m, c: "Nothing is lost. The post is tried again at the next run.", None),
    _R("WEBHOOK_ERROR", "failed", r"Webhook (?:did not answer|answered with an error)",
       lambda m, c: "The service that receives your posts (webhook) did not accept the post.", lambda m, c: "Check that it is switched on and that its address under Connections is right, then press Retry.", lambda m, t, c: redact(t, 240)),
    _R("CMS_ERROR", "failed", r"(Shopify|Ghost|Webflow) (?:did not answer|answered with an error|gave an answer we cannot read)",
       lambda m, c: f"{m.group(1)} did not accept the post.", lambda m, c: "Press Retry in a few minutes. If it keeps failing, copy the details and send them to your web helper.", lambda m, t, c: redact(t, 240)),
    _R("CMS_PICTURE_STORE", "failed", r"the picture store answered",
       lambda m, c: "The pictures of the post could not be saved.", lambda m, c: "Ask your web helper to finish the latest database update, then choose Rewrite if you want pictures.", lambda m, t, c: redact(t, 200)),
    # --- skipped by design: Waiting, never Failed ---------------------------------------------------------------------------------
    _R("OUTSIDE_WINDOW", "waiting", r"outside publish window\D*(\d+)\D+(\d+)",
       lambda m, c: f"Posts only go live between {_hours(m)}, and it is outside that time now.", lambda m, c: "Nothing to do. It will go out by itself at the next open time slot."),
    _R("DAILY_CAP", "waiting", r"cap reached|daily post limit reached|posts? per day limit",
       lambda m, c: "Today's post limit has been reached, so no more posts go live today.", lambda m, c: "Nothing to do. The next post goes out tomorrow. You can raise the daily limit in settings if you want more."),
    _R("SPACING", "waiting", r"spacing: next post at least (\d+) min",
       lambda m, c: f"A post went live a short while ago. Posts are spaced at least {m.group(1)} minutes apart.", lambda m, c: "Nothing to do. The next one goes out automatically."),
    _R("REVIEW_PENDING", "waiting", r"waiting for reviewer|not reviewed yet|reviewer approval (?:missing|pending)|Mark as reviewed|needs? (?:the )?reviewer",
       lambda m, c: f"{_title(c)} is waiting for you to read and approve it. Health posts are never published without that.", lambda m, c: "Open the post, read it and choose Approve & publish. It goes live after that."),
    _R("GOES_LIVE_ON", "waiting", r"goes live on (\d{4}-\d\d-\d\d)",
       lambda m, c: f"{_title(c)} goes live on {_day(m.group(1))}.", lambda m, c: "Nothing to do. You can change the date on the post."),
    _R("PREPARING", "waiting", r"preparing posts: (\d+) of (\d+) ready",
       lambda m, c: f"Your posts are being prepared: {m.group(1)} of {m.group(2)} ready.", lambda m, c: "Nothing to do. This takes a few minutes for each post."),
    _R("SITE_AGENT_RUNNING", "waiting", r"site agent running: (.*)",
       lambda m, c: redact(m.group(1), 200), lambda m, c: "Nothing to do. This takes a few minutes."),
    _R("ENOUGH_TO_READ", "waiting", r"enough posts: (\d+) of (\d+)",
       lambda m, c: f"{m.group(1)} post(s) are already waiting for you or being written, and you asked for {m.group(2)}.", lambda m, c: "Read and approve the posts that are ready, or raise the number of posts, then press Prepare my posts."),
    _R("NO_NEW_TOPIC", "waiting", r"no new topic to write about",
       lambda m, c: "No new topic was found for a post.", lambda m, c: "Add more files, or change the focus words, then press Prepare my posts."),
    _R("PUBLISHING_OFF", "waiting", r"posts per day is set to 0",
       lambda m, c: "Publishing is switched off for this site, because the number of posts per day is set to 0.", lambda m, c: "Set posts per day to 1 or more in settings. Approved posts go out after that."),
    _R("WRITING_INTERRUPTED", "waiting", r"writing was interrupted",
       lambda m, c: f"The writing of {_title(c, 'a post')} stopped half-way. It will be written again at the next run.", lambda m, c: "Nothing to do. To start sooner, press Write."),
    _R("TOPICS_IN_LINE", "waiting", r"(\d+) more approved topics? in line",
       lambda m, c: f"{m.group(1)} more approved topic(s) are in line. Only a few posts are written in each run.", lambda m, c: "Nothing to do. They are written in the next runs."),
    _R("NO_APPROVED_IDEAS", "waiting", r"no approved ideas waiting",
       lambda m, c: "There is no approved topic to write about yet.", lambda m, c: "Open the Weekly plan and approve a topic. The next post is written after that."),
    _R("PLAN_LIMIT", "waiting", r"plan limit for this month: (\d+) of (\d+) posts",
       lambda m, c: f"Your plan includes {m.group(2)} posts a month and {m.group(1)} have been written, so no new posts are written this month. Posts you approved still go live.", lambda m, c: "Writing starts again on the 1st. To write more now, open Plan and usage and choose a bigger plan."),
    _R("PLAN_TRIAL_ENDED", "waiting", r"plan trial has ended",
       lambda m, c: "Your trial has ended, so no new posts are written. Posts you approved still go live.", lambda m, c: "Open Plan and usage and choose a plan. Writing continues after that."),
    _R("PLAN_ON_HOLD", "waiting", r"plan on hold",
       lambda m, c: "This account is on hold, so no new posts are written. Posts you approved still go live.", lambda m, c: "Open Plan and usage to see how to switch the account on again."),
    _R("SITE_PAUSED", "skipped", r"site paused|paused: no publishing",
       lambda m, c: "This site is paused, so nothing runs for it.", lambda m, c: "Switch the site back on when you want work to continue."),
    _R("NOT_PUBLISHED_SKIPPED", "waiting", r"not published \(publish_one skipped",
       lambda m, c: f"{_title(c)} was held back and will be tried again at the next run.", lambda m, c: "Nothing to do unless it stays here for more than a day."),
    _R("DATA_NOT_AVAILABLE", "skipped", r"DATA NOT AVAILABLE|GSC_SERVICE_ACCOUNT|search console queries skipped",
       lambda m, c: "Google Search Console numbers are not connected for this site, so that part was skipped.", lambda m, c: "Connect Search Console if you want those numbers. Everything else works without it."),

    # --- start-from-dashboard / access keys ---------------------------------------------------------------------------------------
    _R("TASK_START_NOT_SET_UP", "failed", r"Not configured \(GITHUB_TOKEN|Run now is not configured",
       lambda m, c: "The Run button on the dashboard is not switched on yet. Scheduled runs still work.", lambda m, c: "Ask your web helper to finish the one-time setup for the Run button.",
       lambda m, t, c: "Set GITHUB_TOKEN and GITHUB_REPO in the dashboard hosting environment."),
    _R("TASK_START_KEY_EXPIRED", "failed", r"GitHub refused: ?40[13]|Bad credentials|github[^|]{0,80}\b401\b|\b401\b[^|]{0,80}github",
       lambda m, c: "The key that lets the dashboard start tasks has expired or was turned off, so the task could not be started.", lambda m, c: "Ask your web helper to make a new access key and add it to the dashboard. Then press Retry.",
       lambda m, t, c: "GitHub rejected GITHUB_TOKEN (401/403). Create a new fine-grained token with Actions: read/write on the repo and update GITHUB_TOKEN."),
    _R("TASK_START_REFUSED", "failed", r"GitHub refused: ?(\d+)",
       lambda m, c: "The dashboard could not start the task (the service that runs tasks refused the request).", lambda m, c: "Wait a few minutes and press Retry. If it keeps happening, send the details to your web helper.",
       lambda m, t, c: "GitHub workflow dispatch refused: HTTP " + m.group(1)),

    # --- missing logins ------------------------------------------------------------------------------------------------------------
    _R("FTP_SECRET_MISSING", "failed", r"Add the GitHub secrets (\w+?)_FTP_HOST",
       lambda m, c: f"The agent cannot reach this website's files because the upload login details were never added {_site_word(c)}.", lambda m, c: "Ask your web helper to add the website's file-upload login details, then press Retry.",
       lambda m, t, c: f"Add the GitHub secrets {m.group(1)}_FTP_HOST, {m.group(1)}_FTP_USER and {m.group(1)}_FTP_PASSWORD for this site"),
    _R("WP_SECRET_MISSING", "failed", r"Add the GitHub secrets (\w+?)_WP_USER",
       lambda m, c: f"The agent cannot log in to the WordPress site because its login details were never added {_site_word(c)}.", lambda m, c: "Ask your web helper to add the WordPress login details for this site, then press Retry.",
       lambda m, t, c: f"Add the GitHub secrets {m.group(1)}_WP_USER and {m.group(1)}_WP_APP_PASSWORD for this site"),
    _R("DB_CONFIG_MISSING", "failed", r"KeyError: '?(SUPABASE_SERVICE_KEY|SUPABASE_URL)",
       lambda m, c: "The agent could not reach its database because a setup value is missing.", lambda m, c: "Ask your web helper to check the agent's database settings.",
       lambda m, t, c: "Missing env var " + m.group(1)),
    _R("DB_TABLE_MISSING", "failed", r"PGRST20\d|Could not find the table|relation \"?\w+\"? does not exist|schema cache",
       lambda m, c: "A part of the database that this task needs has not been set up yet.", lambda m, c: "Ask your web helper to finish the latest database update, then press Retry.",
       lambda m, t, c: "Run the pending schema_v*.sql in Supabase. " + redact(t, 120)),

    # --- FTP / files ---------------------------------------------------------------------------------------------------------------
    _R("FTP_LOGIN_FAILED", "failed", r"(?:error_perm|ftplib|FTP)[^|]{0,40}\b530\b|\b530[ -](?:login|user|auth|access|cannot|not logged|permission)|login incorrect|authentication failed|AuthenticationException|not logged in",
       lambda m, c: "The website's file server refused the login, so nothing could be uploaded.", lambda m, c: "Ask your web helper to check that the website's file-upload username and password are still correct (they may have been changed), then press Retry.",
       lambda m, t, c: "FTP/SFTP login rejected (530). Update the *_FTP_USER / *_FTP_PASSWORD secrets."),
    _R("FTP_UNREACHABLE", "failed", r"Connection refused|Name or service not known|getaddrinfo|Network is unreachable|No route to host|\[Errno 1(?:01|11|13)\]|EOFError|Connection reset",
       lambda m, c: "The agent could not connect to the website's file server.", lambda m, c: "Press Retry in a few minutes. If it fails again, ask your web helper to check the file-server address and that the hosting is up.",
       lambda m, t, c: redact(t, 160)),
    _R("TEMPLATE_NO_SLOT", "failed", r"template page (\S+) has no <main>",
       lambda m, c: "The page used as the blog design could not be used because it has no place for the post text.", lambda m, c: "Ask your web helper to mark where post text goes on the template page, or choose another template page for this site.",
       lambda m, t, c: "Put <!--SAB-CONTENT--><!--/SAB-CONTENT--> in " + m.group(1) + " or set template_url."),
    _R("TEMPLATE_NOT_FOUND", "failed", r"template[^|]{0,120}(?:not found|could not find|404)|Could not find the file for [^|]{0,200}template|404[^|]{0,120}template",
       lambda m, c: "The page used as the blog design could not be found on the website.", lambda m, c: "Ask your web helper to check the template page address for this site, then press Retry.",
       lambda m, t, c: "template_url missing or wrong; the file is not under ftp_root. " + redact(t, 160)),
    _R("FTP_FILE_NOT_FOUND", "failed", r"Could not find the file for (\S+) under (\S+)",
       lambda m, c: "The agent could not find that page's file on the website's server.", lambda m, c: "Ask your web helper to check the website's main folder setting, or confirm the page still exists, then press Retry.",
       lambda m, t, c: f"No file for {m.group(1)} under {m.group(2)}: check site setting ftp_root."),
    _R("FTP_ROOT_EMPTY", "failed", r"FTP folder has no pages|check the site setting ftp_root",
       lambda m, c: "The website's main folder looks empty to the agent, so it cannot find any pages.", lambda m, c: "Ask your web helper to check the website's main folder setting.",
       lambda m, t, c: "ftp_root points at an empty or wrong folder. " + redact(t, 160)),
    _R("FTP_LIST_FAILED", "failed", r"Could not list the FTP folder",
       lambda m, c: "The agent could not read the list of pages on the website's server.", lambda m, c: "Press Retry. If it fails again, ask your web helper to check the file-server permissions.",
       lambda m, t, c: redact(t, 200)),
    _R("SITEMAP_HOST_MISMATCH", "failed", r"sitemap lists another domain|sitemap[^|]{0,60}(?:host|domain) mismatch|host mismatch",
       lambda m, c: "The website's sitemap lists a different web address than the one this site uses, so the page could not be matched.", lambda m, c: "Ask your web helper to add the other address as an alias for this site, or fix the sitemap, then press Retry.",
       lambda m, t, c: "Sitemap host differs from wp_base: set host_aliases. " + redact(t, 120)),
    _R("SITEMAP_PAGE_NOT_FOUND", "failed", r"page not found in the site's sitemap|page id not found|not among the \d+ page file",
       lambda m, c: "The page could not be matched to the website's sitemap or files, so it was not changed.", lambda m, c: "Check that the page still exists at that address. If you moved it, run a new audit. Otherwise ask your web helper to check the sitemap and the website's main folder.",
       lambda m, t, c: redact(t, 260)),
    _R("SITEMAP_MISSING", "failed", r"No readable sitemap|not in the sitemap",
       lambda m, c: "The new page does not appear in the website's sitemap, so Google may be slow to find it.", lambda m, c: "Ask your web helper to check the sitemap plugin or file, then request indexing.",
       lambda m, t, c: redact(t, 160)),

    # --- WordPress -----------------------------------------------------------------------------------------------------------------
    _R("WP_LOGIN_REJECTED", "failed", r"WordPress 40[13] on",
       lambda m, c: "WordPress refused the agent's login, so nothing could be changed.", lambda m, c: "Ask your web helper to create a new application password in WordPress and update it. Then press Retry.",
       lambda m, t, c: redact(t, 200)),
    _R("WP_PLUGIN_MISSING", "failed", r"WordPress 404 on /|rest_no_route|seo-agent/v1",
       lambda m, c: "The agent's helper plugin is not installed or not switched on in WordPress.", lambda m, c: "Ask your web helper to install and activate the SEO Agent plugin.",
       lambda m, t, c: redact(t, 200)),
    _R("WP_SITE_ERROR", "failed", r"WordPress 5\d\d on",
       lambda m, c: "The WordPress site returned an error, so the change was not made.", lambda m, c: "Press Retry in a few minutes. If it keeps failing, ask your web helper to check the website.",
       lambda m, t, c: redact(t, 200)),
    _R("PAGE_NOT_LIVE", "failed", r"did not show on the live page|live page does not show",
       lambda m, c: "The change was saved but did not appear on the live page, so it was undone.", lambda m, c: "Clear the site's page cache and press Retry. If it fails again, ask your web helper.",
       None),
    _R("FEATURED_IMAGE_MISSING", "failed", r"Featured image missing|no featured image",
       lambda m, c: f"{_title(c)} has no main picture yet.", lambda m, c: "Add a main (featured) image to the post in WordPress. It publishes at the next run.", None),

    # --- writing assistant ----------------------------------------------------------------------------------------------------------
    _R("LLM_QUOTA", "failed", r"credit balance|insufficient[_ ]quota|plans & billing|purchase credits|quota (?:exceeded|exhausted)|exceeded your current quota|usage limit",
       lambda m, c: "The writing assistant account has run out of credit or hit its usage limit.", lambda m, c: "Ask your web helper to top up or raise the limit on the writing-assistant account, then press Retry.",
       lambda m, t, c: redact(t, 200)),
    _R("LLM_KEY_INVALID", "failed", r"invalid x-api-key|AuthenticationError|invalid api key|incorrect api key",
       lambda m, c: "The writing assistant rejected the agent's key, so nothing could be written.", lambda m, c: "Ask your web helper to replace the writing-assistant key, then press Retry.",
       lambda m, t, c: redact(t, 200)),
    _R("LLM_KEY_MISSING", "failed", r"no ANTHROPIC_API_KEY|LLMUnavailable|LLM_DISABLED|anthropic package missing",
       lambda m, c: "The writing assistant is not switched on, so nothing could be written.", lambda m, c: "Ask your web helper to add the writing-assistant key, then press Retry.",
       lambda m, t, c: "ANTHROPIC_API_KEY missing, LLM_DISABLED=1 or the anthropic package is not installed."),
    _R("LLM_BUSY", "failed", r"RateLimitError|rate[_ ]limit|(?:HTTP|status[_ ]code|Error code)[: =]*429|overloaded|(?:HTTP|status[_ ]code|Error code)[: =]*529",
       lambda m, c: "The writing assistant is very busy right now.", lambda m, c: "Wait a few minutes and press Retry.", lambda m, t, c: redact(t, 160)),
    _R("LLM_BAD_REPLY", "failed", r"returned no article|no JSON in reply|Could not read Claude's list|reply is not a JSON|Claude reply unusable",
       lambda m, c: "The writing assistant gave an answer the agent could not use.", lambda m, c: "Press Retry. This usually clears on the second try.", lambda m, t, c: redact(t, 160)),

    # --- publishing quality gates ------------------------------------------------------------------------------------------------
    _R("QUALITY_CHECK_FAILED", "failed", r"publisher gate (\w+)",
       lambda m, c: f"{_title(c)} did not pass an automatic quality check, so it was not published.", lambda m, c: "Open the post to see what is wrong, then change the text yourself or choose Rewrite.",
       lambda m, t, c: redact(t, 240)),
    _R("SAFETY_REFUSED", "failed", r"RISKY fix was auto-approved|banned term|competitor name|ranking or guarantee claim|Rating or Review schema",
       lambda m, c: "The agent stopped a change because it broke a safety rule for this site.", lambda m, c: "Nothing was changed. Open the item and edit the wording or choose a different fix.", lambda m, t, c: redact(t, 200)),
    _R("FIX_NOT_SUPPORTED", "failed", r"connector cannot write this fix type|no automatic edit for fix type",
       lambda m, c: "This kind of fix cannot be applied automatically on this site.", lambda m, c: "Apply the fix by hand using the steps shown on the item.", None),
    _R("TEXT_NOT_FOUND", "failed", r"are not in the text of this page|was not found on this page|is not on this page|not in normal body text|not found in the file",
       lambda m, c: "The words or heading this change needs are no longer on the page, so nothing was changed.", lambda m, c: "Run a new audit to get a suggestion that fits the page as it is now.", None),

    # --- other services / network -------------------------------------------------------------------------------------------------------
    _R("SITE_BLOCKING_AGENT", "failed", r"site may be blocking the agent",
       lambda m, c: "The website did not let the agent read its pages.", lambda m, c: "Press Retry later. If it keeps failing, ask your web helper to allow the agent through the site's security settings.", lambda m, t, c: redact(t, 160)),
    _R("COMPETITOR_PAGES_UNREADABLE", "failed", r"none of the competitor pages could be read",
       lambda m, c: "The comparison pages could not be read, so no ideas were made from them.", lambda m, c: "Try a different comparison page address.", None),
    _R("SERP_SERVICE_ERROR", "failed", r"DataForSEO",
       lambda m, c: "The service that checks Google results returned an error.", lambda m, c: "Press Retry later. If it keeps failing, ask your web helper to check that account.", lambda m, t, c: redact(t, 200)),
    # generic, last: timeouts before nothing else matches
    _R("TIMEOUT", "failed", r"timed out|timeout|TimeoutError|ReadTimeout|ConnectTimeout|deadline exceeded",
       lambda m, c: "The task took too long and was stopped (the website or a service was slow to answer).", lambda m, c: "Press Retry. Slow moments usually pass. If it times out again, try later in the day.", lambda m, t, c: redact(t, 160)),
]
RULE_BY_CODE = {r[0]: r for r in RULES}
CODES = tuple(RULE_BY_CODE) + (UNKNOWN,)


class Reason(dict):
    """dict with attribute access: code, plain, fix, state, tech, retryable."""
    __getattr__ = dict.get


def explain_full(x, ctx=None, task=None):
    """Classify an exception or message. Always returns a Reason; never raises.
    ctx (all optional): domain, site_id, title (post title), reviewer_name, template_url (a file-not-found for this URL is a template problem),
    sitemap_host_differs (the sitemap lists another host: 'page not found' becomes the host-mismatch reason)."""
    try:
        text = _text(x); ctx = ctx or {}
        for code, state, rx, plain, fix, tech in RULES:
            m = rx.search(text)
            if m:
                if code == "FTP_FILE_NOT_FOUND" and ctx.get("template_url") and str(ctx["template_url"]) in text: code, state, rx, plain, fix, tech = RULE_BY_CODE["TEMPLATE_NOT_FOUND"]
                if code == "SITEMAP_PAGE_NOT_FOUND" and ctx.get("sitemap_host_differs"): code, state, rx, plain, fix, tech = RULE_BY_CODE["SITEMAP_HOST_MISMATCH"]
                return Reason(code=code, state=state, plain=plain(m, ctx), fix=fix(m, ctx), tech=(tech(m, text, ctx) if tech else redact(text, 300)), retryable=state == "failed")
        return Reason(code=UNKNOWN, state="failed", plain="Something unexpected stopped this task.", fix="Press Retry. If it keeps happening, copy the details and send them to your web helper.",
                      tech=redact(text, 300) or "no details", retryable=True)
    except Exception as e:   # the explainer must never be the thing that fails
        return Reason(code=UNKNOWN, state="failed", plain="Something unexpected stopped this task.", fix="Press Retry. If it keeps happening, send the details to your web helper.", tech="explain failed: " + redact(e, 100), retryable=True)

def explain(x, ctx=None):
    """Contract helper: (code, plain, fix)."""
    r = explain_full(x, ctx); return r["code"], r["plain"], r["fix"]


# ---------- task_status writer ----------
_covered = set()
_touched = set()     # (site, task) written during this process; each() uses it so a waiting note is not overwritten by a generic ok
_now = lambda: dt.datetime.now(dt.timezone.utc)

def _parse(ts):
    try: return dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except Exception: return None

def latest(site_id, task, store=sb):
    rows = store.select("task_status", site_id=f"eq.{site_id}", task=f"eq.{task}", order="created_at.desc,id.desc", limit="1"); return rows[0] if rows else None

def record(site_id, task, state, x=None, *, ctx=None, store=sb, now=None):
    """Insert one task_status row. Returns the row dict, None when deduped, False when it could not be saved. Never raises.
    The catalogue is the authority: a message it knows as waiting/skipped is stored that way even if the caller said 'failed'."""
    task = real_task(task)
    try:
        if state not in STATES: state = "failed"
        if state == "ok": r = Reason(code="OK", plain="", fix="", tech="")
        else:
            r = explain_full(x, ctx, task)
            if r["code"] != UNKNOWN: state = r["state"]
            elif state in ("waiting", "skipped"):
                r.update(plain=redact(x, 200) or "Waiting.", fix="Nothing to do. It will run by itself.", retryable=False)
        _touched.add((site_id, task))
        code, plain = (None, None) if state == "ok" else (r["code"], r["plain"])
        try:
            last = latest(site_id, task, store); t = now or _now(); lt = _parse(last.get("created_at")) if last else None
            if last and lt and last.get("state") == state and last.get("reason_code") == code and (last.get("reason_plain") or None) == plain \
               and 0 <= (t - lt).total_seconds() < DEDUP_SECONDS: return None
        except Exception: pass   # cannot read the last row: just write
        row = {"site_id": site_id, "task": str(task)[:80], "label": label_for(task), "state": state, "reason_code": code, "reason_plain": plain,
               "fix_hint": None if state == "ok" else r["fix"], "retry_action": retry_for(task) if state == "failed" else None, "detail": None if state == "ok" else r["tech"]}
        return (store.insert("task_status", [row]) or [row])[0]
    except Exception as e:
        print("status not saved:", redact(e, 100)); return False

def fail(site_id, task, x, ctx=None, store=sb):
    """A task failed with an exception or message. If the catalogue says it is really a by-design wait, it is stored as waiting."""
    r = record(site_id, task, "failed", x, ctx=ctx, store=store)
    if ":" in str(task): _covered.add((site_id, base_task(task)))
    return r
def fail_unless_covered(site_id, task, x, ctx=None, store=sb):
    """run.each() uses this: a per-item failure (task 'publisher:post:12') already explained the run, so no second card for the same module."""
    task = real_task(task)
    if (site_id, base_task(task)) in _covered: return None
    return fail(site_id, task, x, ctx, store)
def waiting(site_id, task, text, ctx=None, store=sb, echo=True):
    """Skipped by design. Prints the line (so existing logs stay the same) and stores 'Waiting: reason'."""
    if echo: print(text)
    return record(site_id, task, "waiting", text, ctx=ctx, store=store)
def skipped(site_id, task, text, ctx=None, store=sb, echo=True):
    if echo: print(text)
    return record(site_id, task, "skipped", text, ctx=ctx, store=store)
def ok(site_id, task, store=sb): return record(site_id, task, "ok", store=store)
def ok_unless_touched(site_id, task, store=sb):
    """Called by run.each() after a clean run: records ok unless this run already stored a waiting/skipped/failed note for the task."""
    task = real_task(task)
    if (site_id, task) in _touched: return None
    return record(site_id, task, "ok", store=store)
def handled(site_id, task):
    """The task wrote its own row already: run.each() adds neither an ok nor a second failure."""
    _touched.add((site_id, task)); _covered.add((site_id, base_task(task)))
def begin(site_id, task):
    """Start of one site's run: forget what an earlier run in this process touched."""
    b = base_task(real_task(task))
    for k in [k for k in _touched | _covered if k[0] == site_id and base_task(k[1]) == b]: _touched.discard(k); _covered.discard(k)
def clear_stale_waiting(site_id, base, store=sb):
    """After a clean run: per-item 'waiting' notes ('publisher:post:12') that this run did not repeat are over (post published, deleted or approved). Writes ok for them."""
    base = real_task(base)
    try:
        rows = store.select("task_status", site_id=f"eq.{site_id}", task=f"like.{base}:*", order="created_at.desc,id.desc", limit="300"); seen = set(); n = 0
        for r in rows:
            if r["task"] in seen: continue
            seen.add(r["task"])
            if r.get("state") == "waiting" and (site_id, r["task"]) not in _touched and record(site_id, r["task"], "ok", store=store): n += 1
        return n
    except Exception as e:
        print("status not cleaned:", redact(e, 100)); return 0

_ITEM = re.compile(r"^(publisher|content|draft|pictures):(post|topic):(\d+)$")
def close_finished(site_id, store=sb):
    """Cards about one post or topic ('publisher:post:12') end when that item is over: published, rejected, rewritten or deleted. Writes ok for them. Never raises."""
    try:
        rows = store.select("task_status", site_id=f"eq.{site_id}", order="created_at.desc,id.desc", limit="1000"); seen, open_ = set(), []
        for r in rows:
            m = _ITEM.match(str(r.get("task") or ""))
            if not m or r["task"] in seen: continue
            seen.add(r["task"])
            if r.get("state") in ("failed", "waiting"): open_.append((r["task"], m.group(1), m.group(2), int(m.group(3))))
        if not open_: return 0
        posts = {p["id"]: p for p in store.select("content_posts", site_id=f"eq.{site_id}", select="id,status,issues")}
        topics = {i["id"]: i.get("status") for i in store.select("content_ideas", site_id=f"eq.{site_id}", select="id,status")}; n = 0
        for task, kind, what, i in open_:
            if what == "topic": over = topics.get(i) not in ("approved", "drafting")
            else:
                p = posts.get(i) or {}; st = p.get("status"); blocked = any(str(x).startswith("Needs changes") for x in p.get("issues") or [])
                over = st in (None, "rejected") or (st == "published" and not (kind == "publisher" and blocked)) or (kind == "draft" and st != "needs_changes")
            if over and ok(site_id, task, store) is not False: n += 1
        return n
    except Exception as e:
        print("status not cleaned:", redact(e, 100)); return 0
