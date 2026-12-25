"""How many posts a website's plan still allows this month (schema_v41.sql: site_allowance). Used before WRITING only: an approved post is always published.
Fails open: before schema_v41, or when the answer cannot be read, there is no limit."""
import datetime as dt, requests
from . import sb

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def allowance(site_id):
    """{plan, posts_used, posts_limit, status} or None = no plans in this database."""
    try:
        r = requests.post(sb._u("rpc/site_allowance"), headers=sb._h(), json={"p_site": site_id}, timeout=20)
        if r.ok: return r.json()
        if r.status_code != 404: print("plan limit not read:", r.status_code)
    except KeyError: pass                                  # no database settings (tests)
    except Exception as e: print("plan limit not read:", type(e).__name__)
    return None


def _room(a):
    """(posts still allowed, or None = no limit; reason in the words failure_reasons knows)"""
    if not isinstance(a, dict): return None, ""
    if a.get("status") == "paused": return 0, "plan on hold"
    if a.get("status") == "trial_ended": return 0, "plan trial has ended"
    if a.get("posts_limit") is None: return None, ""
    used, limit = int(a.get("posts_used") or 0), int(a["posts_limit"])
    return max(0, limit - used), f"plan limit for this month: {used} of {limit} posts"


def allowed(site_id, n):
    """-> (how many of n new posts may be written now, reason when it is fewer)"""
    room, why = _room(allowance(site_id))
    return (n, "") if room is None or room >= n else (room, why)


def trim(site_id, ideas):
    """The topics that may be written now, in the same order. A topic that already counted this month (Rewrite) does not count again."""
    room, why = _room(allowance(site_id))
    if room is None or room >= len(ideas): return ideas, ""
    counted = set()
    if why.startswith("plan limit"):
        start = dt.datetime.now(IST).replace(day=1, hour=0, minute=0, second=0, microsecond=0).astimezone(dt.timezone.utc)
        try: counted = {p.get("idea_id") for p in sb.select("content_posts", site_id=f"eq.{site_id}", select="idea_id", created_at=f"gte.{start.strftime('%Y-%m-%dT%H:%M:%SZ')}", limit="5000")} - {None}
        except Exception as e: print("rewrites not read:", type(e).__name__)
    out = []
    for i in ideas:
        if i["id"] in counted: out.append(i)
        elif room > 0: out.append(i); room -= 1
    return out, ("" if len(out) == len(ideas) else why)
