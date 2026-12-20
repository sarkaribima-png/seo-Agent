"""publisher.publish_site writes 'Waiting: reason' (not failed) for skip-by-design, and a plain reason for real failures. Needs agent_hot_files.patch applied."""
import pytest
from test_publisher import env, post, go, at, P   # noqa: F401  (same fixtures as the publisher tests)
from seo_agent import failure_reasons as FR

@pytest.fixture
def ts(env, monkeypatch):
    if not hasattr(P, "FR"): pytest.skip("hot-file patch agent_hot_files.patch not applied to publisher.py")
    import datetime as dt
    from seo_agent import sb
    env.t["task_status"] = []; FR._touched.clear(); FR._covered.clear(); raw_ins, raw_sel = sb.insert, sb.select
    # the database fills created_at and honours order=created_at.desc; the in-memory Store does neither
    monkeypatch.setattr(sb, "insert", lambda t, rows: raw_ins(t, [{**r, "created_at": dt.datetime.now(dt.timezone.utc).isoformat()} for r in rows] if t == "task_status" else rows))
    monkeypatch.setattr(sb, "select", lambda t, **p: (raw_sel(t, **{k: v for k, v in p.items() if k != "order"})[::-1] if t == "task_status" and not any(v.startswith("like.") for v in p.values() if isinstance(v, str)) else raw_sel(t, **p)))
    return env
def rows(s, task=None): return [r for r in s.t["task_status"] if task is None or r["task"] == task]

def test_outside_window_is_waiting(ts):
    post(ts, 1); go(ts, at(2026, 11, 10, 8))
    r = rows(ts)[-1]; assert r["state"] == "waiting" and r["reason_code"] == "OUTSIDE_WINDOW" and r["retry_action"] is None and "9 AM and 9 PM" in r["reason_plain"]

def test_cap_reached_is_waiting(ts):
    post(ts, 1); post(ts, 2); go(ts, at(2026, 11, 10, 10)); go(ts, at(2026, 11, 10, 15))
    assert rows(ts, "publisher")[-1]["reason_code"] == "DAILY_CAP" and rows(ts, "publisher")[-1]["state"] == "waiting"

def test_reviewer_pending_is_waiting_per_post(ts):
    ts.site.update(profile="medical", reviewer_required=True, reviewer_name="Dr. Ashish Khare")
    p = post(ts, 1); go(ts, at(2026, 11, 10, 10))
    r = rows(ts, f"publisher:post:{p['id']}")[-1]
    assert r["state"] == "waiting" and r["reason_code"] == "REVIEW_PENDING" and "Dr. Ashish Khare" in r["reason_plain"] and "Post 1" in r["reason_plain"]
    assert ts.published == []                                  # gate unchanged: nothing auto-approved

def test_gate_failure_is_failed_with_plain_reason(ts):
    p = post(ts, 1, html="<p>short</p>"); go(ts, at(2026, 11, 10, 10))
    r = rows(ts, f"publisher:post:{p['id']}")[-1]
    assert r["state"] == "failed" and r["reason_code"] == "QUALITY_CHECK_FAILED" and "Post 1" in r["reason_plain"] and r["fix_hint"]

def test_publish_exception_is_recorded_then_reraised(ts, monkeypatch):
    from seo_agent import content
    def boom(site, w, p): raise RuntimeError("Add the GitHub secrets K_FTP_HOST, K_FTP_USER and K_FTP_PASSWORD for this site")
    monkeypatch.setattr(content, "publish_one", boom, raising=False); p = post(ts, 1)
    with pytest.raises(RuntimeError): go(ts, at(2026, 11, 10, 10))
    r = rows(ts, f"publisher:post:{p['id']}")[-1]; assert r["state"] == "failed" and r["reason_code"] == "FTP_SECRET_MISSING" and r["retry_action"] == "publish"

def test_successful_publish_clears_post_task(ts):
    ts.site.update(profile="medical", reviewer_required=True)
    p = post(ts, 1); go(ts, at(2026, 11, 10, 10)); assert rows(ts, f"publisher:post:{p['id']}")[-1]["state"] == "waiting"
    ts.update("content_posts", {"id": p["id"]}, {"reviewed_at": "2026-11-10T01:00:00+00:00"}); go(ts, at(2026, 11, 10, 11))
    assert ts.published == [p["id"]] and rows(ts, f"publisher:post:{p['id']}")[-1]["state"] == "ok"

def test_hourly_repeat_does_not_flood(ts):
    post(ts, 1)
    for h in (1, 2, 3, 4): go(ts, at(2026, 11, 10, h))
    assert len(rows(ts, "publisher")) == 1

def test_paused_site_is_skipped_not_failed(ts, monkeypatch):
    from seo_agent import run as R, wp
    ts.site["mode"] = "paused"
    monkeypatch.setattr(R, "sites", lambda: {"k": ts.site}); monkeypatch.setattr(R, "ensure_site", lambda c: c)
    P.run_site("k", at(2026, 11, 10, 10), get=lambda u: {"status": 404, "text": "", "headers": {}}, inspect=lambda s, u: None)
    assert rows(ts, "publisher")[-1]["state"] == "skipped"
