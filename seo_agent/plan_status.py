"""Keeps content_plan.status in step with the real work, so the owner's plan page always shows where each approved item is:
approved -> drafting (writer started) -> in_review (draft waits for the doctor) -> scheduled (approved, waits for its publishing slot) -> published.
failed = could not be written or published (plain reason in content_plan.reason). A rejected draft becomes skipped.
Rules: never moves backwards except for an explicit send-back or retry, never touches suggested / changed / skipped items (nobody approved them),
never raises (a status note must not stop a post). sync() works out the right status from content_ideas and content_posts, so it also repairs rows after a crash."""
from . import sb
from . import failure_reasons as FR

ORDER = {"approved": 0, "drafting": 1, "in_review": 2, "scheduled": 3, "published": 4}
LIVE = ("approved", "drafting", "in_review", "scheduled", "failed")


def _now():
    import datetime as dt; return dt.datetime.now(dt.timezone.utc).isoformat()

def plain_reason(err):
    """Owner-friendly text for an error."""
    try: return (FR.explain_full(err)["plain"] or "")[:300] or "This post could not be finished. The agent will try again."
    except Exception: return "This post could not be finished. The agent will try again."

def allowed(cur, new, force=False):
    if cur in ("suggested", "changed", "skipped", None): return False
    if cur == new: return False
    if cur == "published": return False
    if new == "failed": return cur in ("approved", "drafting", "in_review", "scheduled")
    if cur == "failed": return new in ORDER
    if new == "skipped": return True
    return force or ORDER.get(new, -1) > ORDER.get(cur, 99)

def mark_idea(idea_id, status, reason=None, force=False, store=sb):
    """Move the plan item that owns this idea. True when a row changed. Never raises."""
    try:
        rows = store.select("content_plan", idea_id=f"eq.{idea_id}")
        if not rows: return False
        cur = rows[0]
        if not allowed(cur["status"], status, force): return False
        store.update("content_plan", {"id": cur["id"]}, {"status": status, "reason": (reason or None) and str(reason)[:300], "updated_at": _now()}); return True
    except Exception as e:
        print("plan status not saved:", str(e)[:100]); return False

def wanted(item, idea, post, site):
    """(status, reason) the plan item should have, from the idea and its newest post. None = leave as is."""
    if post:
        st = post.get("status")
        if st == "published": return "published", None
        if st == "rejected": return "skipped", "The draft was rejected in review."
        if st == "needs_changes":
            iss = [i for i in (post.get("issues") or []) if str(i).startswith("Needs changes")]
            return "in_review", (iss[-1] if iss else "The draft needs changes before it can go live.")[:300]
        if st == "approved":
            need = bool(site.get("reviewer_required") or site.get("profile") == "medical")
            return ("in_review", "Waiting for the doctor's review.") if need and not post.get("reviewed_at") else ("scheduled", None)
        if st == "draft": return "in_review", None
    if idea:
        if idea.get("status") == "drafting": return "drafting", None
        if idea.get("status") == "published": return "published", None
        if idea.get("status") == "drafted" and not post: return "in_review", None
        if idea.get("status") == "approved" and idea.get("error") and int(idea.get("attempts") or 0) >= 2: return "failed", plain_reason(idea["error"])
    return None

def sync(site_id, site=None, store=sb):
    """Bring every open plan item of the site in line with the real work. Returns the number of rows changed. Never raises."""
    n = 0
    try:
        site = site or (store.select("sites", id=f"eq.{site_id}") or [{}])[0]
        items = [r for r in store.select("content_plan", site_id=f"eq.{site_id}") if r.get("idea_id") and r.get("status") in LIVE]
        if not items: return 0
        ideas = {i["id"]: i for i in store.select("content_ideas", site_id=f"eq.{site_id}")}
        posts = {}
        for p in sorted(store.select("content_posts", site_id=f"eq.{site_id}"), key=lambda r: r.get("id") or 0): posts[p.get("idea_id")] = p   # newest wins
        for it in items:
            w = wanted(it, ideas.get(it["idea_id"]), posts.get(it["idea_id"]), site)
            if not w: continue
            status, reason = w
            if status == it["status"] and (reason or None) == (it.get("reason") or None): continue
            if status != it["status"] and not allowed(it["status"], status, force=True): continue
            if status == it["status"] and status != "in_review": continue
            store.update("content_plan", {"id": it["id"]}, {"status": status, "reason": reason, "updated_at": _now()}); n += 1
    except Exception as e: print("plan status sync failed:", str(e)[:100])
    return n
