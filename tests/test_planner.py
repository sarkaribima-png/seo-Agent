"""Plan engine tests. No network: `sb` is replaced by an in-memory fake and llm.ask is mocked."""
import datetime as dt, json, pytest
from seo_agent import planner as P

TODAY = dt.date(2026, 12, 13)   # a Sunday; first publishing week starts Monday 2026-12-14


class FakeSB:
    def __init__(self, tables): self.t = {k: [dict(r) for r in v] for k, v in tables.items()}; self.missing = set(); self.n = 100
    def select(self, table, **params):
        if table in self.missing: raise RuntimeError("relation does not exist")
        rows = list(self.t.get(table, []))
        for k, v in params.items():
            if isinstance(v, str) and v.startswith("eq."): rows = [r for r in rows if str(r.get(k)) == v[3:]]
        off, lim = int(params.get("offset", 0)), int(params.get("limit", 10 ** 9))
        return [dict(r) for r in rows[off:off + lim]]
    def insert(self, table, rows):
        out = []
        for r in rows:
            r = dict(r); r.setdefault("id", self.n); self.n += 1; self.t.setdefault(table, []).append(r); out.append(dict(r))
        return out
    def update(self, table, match, data):
        for r in self.t.get(table, []):
            if all(str(r.get(k)) == str(v) for k, v in match.items()): r.update(data)
    def delete(self, table, match):
        self.t[table] = [r for r in self.t.get(table, []) if not all(str(r.get(k)) == str(v) for k, v in match.items())]


def kw(keyword, volume=None, difficulty=None, domain="rivalclinic.com", url=None, position=5, **k):
    return {"site_id": "s1", "keyword": keyword, "volume": volume, "difficulty": difficulty, "competitor_domain": domain, "url": url, "position": position, **k}

def base(extra=None, settings=None, site=None):
    t = {"sites": [{"id": "s1", "profile": "medical", "reviewer_required": True, "banned_terms": ["miracle"], **(site or {})}],
         "site_settings_owner": [{"site_id": "s1", "max_posts_per_week": 3, "review_capacity_per_week": 5, "posts_per_day_cap": 1, **(settings or {})}],
         "competitor_keywords": [kw("hair transplant cost in delhi", 1300, 28, url="https://rivalclinic.com/cost"),
                                 kw("hair fall causes in women", 880, 35, domain="other-site.com"),
                                 kw("prp vs hair transplant", 320, 20),
                                 kw("what is fue hair transplant", 2400, 41)],
         "competitor_pages": [{"site_id": "s1", "url": "https://rivalclinic.com/cost", "competitor_domain": "rivalclinic.com", "traffic": 5200, "top_keyword": "hair transplant cost in delhi"}],
         "content_posts": [], "content_ideas": [], "content_plan": [], "gsc_daily": [], "task_status": []}
    t.update(extra or {}); return FakeSB(t)

@pytest.fixture
def env(monkeypatch):
    def make(extra=None, settings=None, site=None):
        f = base(extra, settings, site); monkeypatch.setattr(P, "sb", f); return f
    monkeypatch.setenv("LLM_DISABLED", "1")
    return make


# ---- helpers
def test_tokens_and_conflict():
    a, b = P.tokens("Hair transplant cost"), P.tokens("hair-transplant costs in delhi")
    assert P.conflict(a, b)                                            # subset with >=3 tokens
    assert not P.conflict(P.tokens("hair transplant cost"), P.tokens("hair transplant recovery"))
    assert P.related(P.tokens("hair transplant cost"), P.tokens("hair transplant recovery"))
    assert not P.conflict(P.tokens("hair"), P.tokens("skin"))

def test_infer_types():
    assert P.infer("hair transplant cost in delhi")[0] == "cost"
    assert P.infer("prp vs hair transplant")[1] == "comparison"
    assert P.infer("book hair transplant appointment")[1] == "transactional"
    assert P.infer("hair fall causes in women")[0] == "symptoms"
    assert P.infer("hair transplant")[0] == "guide"

def test_title_case_and_template():
    assert P.title_case("what is fue hair transplant") == "What Is FUE Hair Transplant"
    t = P.make_title("hair transplant cost in delhi", "cost")
    assert t.startswith("Hair Transplant Cost in Delhi") and len(t) <= 70
    assert len(P.make_title("a " * 60, "guide")) <= 70

@pytest.mark.parametrize("txt", ["Best hair clinic", "We guarantee results", "100% safe", "Painless surgery", "#1 doctor", "Top clinic"])
def test_claim_words_flagged(txt): assert P.unsafe_text(txt)

def test_unsafe_banned_and_names():
    assert "banned" in P.unsafe_text("a miracle", ["miracle"])
    names = P.competitor_names({"www.drmolchugh.com"})
    assert P.unsafe_text("dr molchugh hair", (), names) and P.unsafe_text("visit rivalclinic today", (), P.competitor_names({"rivalclinic.com"}))
    assert P.unsafe_text("hair transplant cost", (), names) is None


# ---- frequency
def test_frequency_min_of_limits():
    f = P.frequency({"max_posts_per_week": 5, "review_capacity_per_week": 2}, True)
    assert f["per_week"] == 2 and f["binding"] == "review capacity"
    assert P.frequency({"max_posts_per_week": 3, "review_capacity_per_week": 9}, False)["per_week"] == 3
    assert P.frequency({"max_posts_per_week": 20, "review_capacity_per_week": 30}, True)["per_week"] == 7   # medical: 1 post a day
    assert P.frequency({"max_posts_per_week": 20, "review_capacity_per_week": 30, "posts_per_day_cap": 2}, False)["per_week"] == 14
    assert P.frequency({"max_posts_per_week": 20, "posts_per_day_cap": 3}, True)["per_day"] == 1          # medical ignores a bigger daily cap

def test_frequency_missing_settings_default_and_zero():
    f = P.frequency({}, False); assert f["per_week"] == 1 and f["binding"] == "default"
    assert P.frequency({"max_posts_per_week": 0, "review_capacity_per_week": 3}, False)["per_week"] == 0

def test_schedule_days_and_one_per_day():
    f = P.frequency({"max_posts_per_week": 3}, True)
    s = P.schedule_dates(f, 2, TODAY, {})
    assert [d.weekday() for _, d in s] == [0, 2, 4, 0, 2, 4] and len(s) == 6
    assert s[0][1] == dt.date(2026, 12, 14) and s[0][0] == dt.date(2026, 12, 14)
    f7 = P.frequency({"max_posts_per_week": 7}, True); s7 = P.schedule_dates(f7, 1, TODAY, {})
    assert len({d for _, d in s7}) == len(s7) == 7

def test_schedule_respects_taken_and_future_only():
    f = P.frequency({"max_posts_per_week": 3}, True)
    s = P.schedule_dates(f, 1, TODAY, {dt.date(2026, 12, 14): 1})
    assert len(s) == 2 and dt.date(2026, 12, 14) not in [d for _, d in s]
    assert all(d > TODAY for _, d in P.schedule_dates(f, 3, dt.date(2026, 12, 16), {}))   # midweek start: no past dates

def test_custom_publish_weekdays():
    f = P.frequency({"max_posts_per_week": 2}, True)
    assert [d.weekday() for _, d in P.schedule_dates(f, 1, TODAY, {}, [1, 4])] == [1, 4]


# ---- build
def test_build_basic_ranked_dated(env):
    env(); r = P.build("s1", 2, TODAY, use_llm=False)
    assert r["reason"] is None and len(r["items"]) == 4          # 4 candidate topics, 6 free slots
    scores = [i["score"] for i in r["items"]]; assert scores == sorted(scores, reverse=True)
    dates = [i["publish_date"] for i in r["items"]]; assert dates == sorted(dates) and all(dt.date.fromisoformat(d) > TODAY for d in dates)
    assert r["frequency"]["per_week"] == 3
    top = r["items"][0]; assert top["status"] == "suggested" and top["confidence"] in ("High", "Medium", "Low")

def test_no_competitor_data_gives_plain_reason(env):
    f = env({"competitor_keywords": [], "competitor_pages": []}); r = P.generate("s1", 2, TODAY, use_llm=False)
    assert r["items"] == [] and "No competitor data" in r["reason"]
    assert f.t["task_status"][-1]["state"] == "waiting" and f.t["task_status"][-1]["reason_plain"] == r["reason"]
    assert not f.t["content_plan"]

def test_gap_detection_no_cannibalization(env):
    f = env({"content_posts": [{"id": 1, "site_id": "s1", "title": "Hair Transplant Cost Guide", "status": "published", "publish_url": "https://x.com/hair-transplant-cost-in-delhi/"}]})
    r = P.build("s1", 2, TODAY, use_llm=False)
    kws = [i["primary_keyword"] for i in r["items"]]
    assert "hair transplant cost in delhi" not in kws
    sk = [s for s in r["skipped"] if s["keyword"] == "hair transplant cost in delhi"]
    assert sk and "already cover" in sk[0]["reason"]

def test_existing_gsc_page_counts_as_covered(env):
    env({"gsc_daily": [{"site_id": "s1", "page": "https://x.com/prp-vs-hair-transplant/", "impressions": 100, "clicks": 3, "position": 14, "date": "2026-12-01"}]})
    r = P.build("s1", 2, TODAY, use_llm=False)
    assert "prp vs hair transplant" not in [i["primary_keyword"] for i in r["items"]]

def test_existing_idea_and_owner_skipped_not_resuggested(env):
    env({"content_ideas": [{"id": 5, "site_id": "s1", "title": "x", "primary_keyword": "hair fall causes in women", "status": "rejected"}],
         "content_plan": [{"id": 9, "site_id": "s1", "primary_keyword": "prp vs hair transplant", "status": "skipped", "title": "t"}]})
    ks = [i["primary_keyword"] for i in P.build("s1", 2, TODAY, use_llm=False)["items"]]
    assert "hair fall causes in women" not in ks and "prp vs hair transplant" not in ks

def test_near_duplicate_candidates_collapse(env):
    env({"competitor_keywords": [kw("hair transplant cost", 5000, 30), kw("hair transplant cost in delhi", 900, 30), kw("hair transplant recovery", 700, 30)], "competitor_pages": []})
    ks = [i["primary_keyword"] for i in P.build("s1", 2, TODAY, use_llm=False)["items"]]
    assert ks.count("hair transplant cost") == 1 and "hair transplant cost in delhi" not in ks and "hair transplant recovery" in ks

def test_related_page_is_evidence_not_exclusion(env):
    env({"gsc_daily": [{"site_id": "s1", "page": "https://x.com/hair-transplant-recovery/", "impressions": 400, "clicks": 4, "position": 12.0, "date": "2026-12-01"},
                       {"site_id": "s1", "page": "https://x.com/hair-transplant-recovery/", "impressions": 600, "clicks": 6, "position": 18.0, "date": "2026-12-02"}],
         "competitor_keywords": [kw("hair transplant cost", 1000, 30)], "competitor_pages": []})
    it = P.build("s1", 1, TODAY, use_llm=False)["items"][0]; e = {x["label"]: x["value"] for x in it["evidence"]}
    assert e["Related page we already have"] == "/hair-transplant-recovery/" and e["Impressions of that page"] == "1,000"
    assert e["Average position of that page"] == "15.6"      # impression-weighted

def test_claims_and_competitor_names_excluded(env):
    env({"competitor_keywords": [kw("best hair transplant clinic", 9000, 20), kw("rivalclinic hair transplant reviews", 4000, 10),
                                 kw("hair transplant guarantee results", 800, 10), kw("hair transplant procedure steps", 600, 25), kw("brand thing", 100, 10, branded=True)], "competitor_pages": []})
    r = P.build("s1", 2, TODAY, use_llm=False); ks = [i["primary_keyword"] for i in r["items"]]
    assert ks == ["hair transplant procedure steps"]
    reasons = {s["keyword"]: s["reason"] for s in r["skipped"]}
    assert "claim word" in reasons["best hair transplant clinic"] and "competitor name" in reasons["rivalclinic hair transplant reviews"] and "brand" in reasons["brand thing"]

def test_titles_never_contain_claims_or_names(env):
    env(); r = P.build("s1", 3, TODAY, use_llm=False)
    for i in r["items"]:
        assert not P.CLAIM.search(i["title"] + i["why"]["text"]) and "rival" not in (i["title"] + i["why"]["text"]).lower()

def test_site_banned_terms_respected(env):
    env({"competitor_keywords": [kw("miracle hair growth tips", 5000, 10), kw("hair growth tips", 100, 10)], "competitor_pages": []})
    assert [i["primary_keyword"] for i in P.build("s1", 2, TODAY, use_llm=False)["items"]] == ["hair growth tips"]

def test_scoring_prefers_volume_and_easy_difficulty(env):
    env({"competitor_keywords": [kw("alpha topic here", 9000, 10), kw("beta topic here", 100, 90), kw("gamma subject there", 2000, 50)], "competitor_pages": []})
    ks = [i["primary_keyword"] for i in P.build("s1", 2, TODAY, use_llm=False)["items"]]
    assert ks == ["alpha topic here", "gamma subject there", "beta topic here"]

def test_missing_numbers_are_data_not_available(env):
    env({"competitor_keywords": [kw("hair loss treatment options", None, None, domain=None, position=None)], "competitor_pages": []})
    it = P.build("s1", 1, TODAY, use_llm=False)["items"][0]
    ev = {x["label"]: x["value"] for x in it["evidence"]}
    assert ev["Monthly searches"] == P.NA and ev["Difficulty (0-100, lower is easier)"] == P.NA and ev["Competing sites ranking for it"] == P.NA
    assert it["confidence"] == "Low" and "DATA NOT AVAILABLE" in it["why"]["text"]
    assert not any(ch.isdigit() for ch in it["why"]["text"])        # no invented numbers

def test_confidence_levels():
    c = dict(volume=500, difficulty=20, traffic=100, domains={"a"}, position=3)
    assert P.confidence(c, None) == "High"
    assert P.confidence({**c, "traffic": None, "domains": {"a"}}, None) == "Medium"
    assert P.confidence({**c, "volume": None, "difficulty": None, "traffic": None, "domains": set()}, None) == "Low"
    assert P.confidence({**c, "traffic": None}, {"impressions": 50}) == "High"

def test_old_column_names_supported(env):
    env({"competitor_keywords": [{"site_id": "s1", "keyword": "pcos diet plan basics", "volume": 700, "kd": 22, "competitor": "old.com", "position": 4, "informational": True}]})
    it = P.build("s1", 1, TODAY, use_llm=False)["items"][0]; e = {x["label"]: x["value"] for x in it["evidence"]}
    assert e["Difficulty (0-100, lower is easier)"] == "22"

def test_own_query_data_used_when_available(env):
    env({"gsc_queries": [{"site_id": "s1", "query": "prp vs hair transplant", "impressions": 900, "clicks": 2, "position": 17.2}]})
    r = P.build("s1", 2, TODAY, use_llm=False); it = next(i for i in r["items"] if i["primary_keyword"] == "prp vs hair transplant")
    e = {x["label"]: x["value"] for x in it["evidence"]}; assert e["Our impressions for this phrase"] == "900" and "own" in it["why"]["score_parts"]

def test_optional_tables_missing_noted_not_fatal(env):
    f = env(); f.missing = {"gsc_daily"}
    r = P.build("s1", 1, TODAY, use_llm=False); assert r["items"] and any("gsc_daily" in g and P.NA in g for g in r["gaps"])

def test_existing_scheduled_items_use_slots(env):
    env({"content_plan": [{"id": 1, "site_id": "s1", "status": "approved", "publish_date": "2026-12-14", "primary_keyword": "zzz other topic", "title": "t"},
                          {"id": 2, "site_id": "s1", "status": "scheduled", "publish_date": "2026-12-16", "primary_keyword": "yyy other topic", "title": "t"}]})
    r = P.build("s1", 1, TODAY, use_llm=False); assert len(r["items"]) == 1       # 3/week, 2 already taken
    assert r["items"][0]["publish_date"] not in ("2026-12-14", "2026-12-16")

def test_zero_per_week(env):
    env(settings={"max_posts_per_week": 0}); r = P.build("s1", 2, TODAY, use_llm=False)
    assert r["items"] == [] and "0" in r["reason"]

def test_all_covered_reason(env):
    env({"content_posts": [{"id": i, "site_id": "s1", "title": k, "status": "published", "publish_url": None} for i, k in enumerate(
        ["hair transplant cost in delhi", "hair fall causes in women", "prp vs hair transplant", "what is fue hair transplant"])]})
    r = P.build("s1", 2, TODAY, use_llm=False); assert r["items"] == [] and "already covered" in r["reason"]


# ---- LLM why
GOOD = "Nobody on your site covers this yet, and about 1,300 people search for it each month."

def test_llm_text_used_when_it_passes_checks(env, monkeypatch):
    env(); calls = []
    from seo_agent import llm
    monkeypatch.setattr(llm, "ask", lambda *a, **k: calls.append((a, k)) or GOOD)
    monkeypatch.delenv("LLM_DISABLED", raising=False)
    it = P.build("s1", 1, TODAY, use_llm=True)["items"][0]
    assert it["why"]["source"] == "ai" and it["why"]["text"] == GOOD and calls and calls[0][1]["agent"] == "planner"
    assert "rivalclinic" not in calls[0][0][1]                                    # facts sent to the model carry no competitor name

@pytest.mark.parametrize("bad", ["It will rank number 1 and 99999 people search.", "Best clinic topic with 1,300 searches.", "See rivalclinic.com for 1,300.", "", "We guarantee 1,300 visits."])
def test_llm_bad_text_falls_back_to_template(env, monkeypatch, bad):
    env(); from seo_agent import llm
    monkeypatch.setattr(llm, "ask", lambda *a, **k: bad)
    it = P.build("s1", 1, TODAY, use_llm=True)["items"][0]
    assert it["why"]["source"] == "template" and "We have no page on this topic yet." in it["why"]["text"]

def test_llm_failure_falls_back(env, monkeypatch):
    env(); from seo_agent import llm
    def boom(*a, **k): raise llm.LLMUnavailable("no key")
    monkeypatch.setattr(llm, "ask", boom)
    assert P.build("s1", 1, TODAY, use_llm=True)["items"][0]["why"]["source"] == "template"

def test_template_only_uses_real_numbers(env):
    env(); it = P.build("s1", 1, TODAY, use_llm=False)["items"][0]
    nums = P._numbers(it["why"]["text"]); allowed = P._numbers(json.dumps(P.facts_for(it)))
    assert nums <= allowed | {"100"}


# ---- save / replace / approve
def test_generate_saves_and_replaces_suggestions_only(env):
    f = env({"content_plan": [{"id": 1, "site_id": "s1", "status": "suggested", "primary_keyword": "old suggestion", "title": "o"},
                              {"id": 2, "site_id": "s1", "status": "changed", "primary_keyword": "owner edited", "title": "o", "publish_date": "2030-01-07"},
                              {"id": 3, "site_id": "other", "status": "suggested", "primary_keyword": "other site", "title": "o"}]})
    r = P.generate("s1", 2, TODAY, use_llm=False)
    kws = [x["primary_keyword"] for x in f.t["content_plan"] if x["site_id"] == "s1"]
    assert "old suggestion" not in kws and "owner edited" in kws and len(kws) == 1 + len(r["items"])
    assert any(x["site_id"] == "other" for x in f.t["content_plan"])
    assert f.t["task_status"][-1]["state"] == "ok"
    saved = [x for x in f.t["content_plan"] if x["status"] == "suggested" and x["site_id"] == "s1"][0]
    assert isinstance(saved["why"], dict) and saved["evidence"] and saved["week_start"] and saved["created_at"]

def test_generate_preview_does_not_write(env):
    f = env(); P.generate("s1", 2, TODAY, use_llm=False, save=False); assert f.t["content_plan"] == [] and f.t["task_status"] == []

def test_generate_unknown_site_fails_with_status(env):
    f = env()
    with pytest.raises(ValueError): P.generate("nope", 2, TODAY, use_llm=False)
    assert f.t["task_status"][-1]["state"] == "failed" and f.t["task_status"][-1]["reason_plain"]

def _saved(f): return [x for x in f.t["content_plan"] if x["site_id"] == "s1"]

def test_approve_inserts_approved_idea(env):
    f = env(); P.generate("s1", 1, TODAY, use_llm=False); item = _saved(f)[0]
    iid = P.approve(item["id"])
    idea = next(i for i in f.t["content_ideas"] if i["id"] == iid)
    assert idea["status"] == "approved" and idea["primary_keyword"] == item["primary_keyword"] and idea["title"] == item["title"] and idea["site_id"] == "s1"
    assert idea["why"] == item["why"]["text"][:300] and idea["decided_at"]
    row = next(x for x in f.t["content_plan"] if x["id"] == item["id"]); assert row["status"] == "approved" and row["idea_id"] == iid

def test_approve_twice_is_idempotent(env):
    f = env(); P.generate("s1", 1, TODAY, use_llm=False); it = _saved(f)[0]
    a = P.approve(it["id"]); b = P.approve(it["id"]); assert a == b and len(f.t["content_ideas"]) == 1

def test_approve_reuses_existing_idea(env):
    f = env(); P.generate("s1", 1, TODAY, use_llm=False); it = _saved(f)[0]
    f.t["content_ideas"].append({"id": 77, "site_id": "s1", "primary_keyword": it["primary_keyword"].upper(), "status": "suggested", "title": "x"})
    assert P.approve(it["id"]) == 77 and len(f.t["content_ideas"]) == 1 and f.t["content_ideas"][0]["status"] == "approved"

def test_approve_skipped_item_refused(env):
    f = env(); P.generate("s1", 1, TODAY, use_llm=False); it = _saved(f)[0]; P.skip(it["id"], "not relevant")
    row = next(x for x in f.t["content_plan"] if x["id"] == it["id"]); assert row["status"] == "skipped" and row["reason"] == "not relevant"
    with pytest.raises(ValueError, match="skipped"): P.approve(it["id"])
    assert f.t["content_ideas"] == []

def test_approve_refuses_unsafe_title_with_plain_reason(env):
    f = env(); P.generate("s1", 1, TODAY, use_llm=False); it = _saved(f)[0]
    f.update("content_plan", {"id": it["id"]}, {"title": "Best clinic in town"})
    with pytest.raises(ValueError, match="change the title"): P.approve(it["id"])
    assert f.t["content_ideas"] == [] and "claim word" in next(x for x in f.t["content_plan"] if x["id"] == it["id"])["reason"]

def test_approve_db_failure_stores_plain_reason(env, monkeypatch):
    f = env(); P.generate("s1", 1, TODAY, use_llm=False); it = _saved(f)[0]
    orig = f.insert
    def bad(t, rows):
        if t == "content_ideas": raise RuntimeError("connection reset")
        return orig(t, rows)
    monkeypatch.setattr(f, "insert", bad)
    with pytest.raises(RuntimeError): P.approve(it["id"])
    row = next(x for x in f.t["content_plan"] if x["id"] == it["id"])
    assert row["status"] == "suggested" and row["reason"].startswith("Your approval could not be saved")
    assert f.t["task_status"][-1]["state"] == "failed"

def test_change_title_and_date(env):
    f = env(); P.generate("s1", 1, TODAY, use_llm=False); it = _saved(f)[0]
    P.change(it["id"], title="A Clear Guide to Hair Care", publish_date="2026-12-23")
    row = next(x for x in f.t["content_plan"] if x["id"] == it["id"])
    assert row["status"] == "changed" and row["publish_date"] == "2026-12-23" and row["week_start"] == "2026-12-21"
    with pytest.raises(ValueError): P.change(it["id"], title="We guarantee results")
    assert P.approve(it["id"])      # a changed item can still be approved

def test_approve_creates_no_post_and_no_reviewer_bypass(env):
    f = env(); P.generate("s1", 1, TODAY, use_llm=False); P.approve(_saved(f)[0]["id"])
    assert f.t.get("content_posts") == [] and all(i["status"] == "approved" for i in f.t["content_ideas"])

def test_cli_preview_and_approve(env, capsys):
    f = env(); assert P.main(["--site", "s1", "--no-ai", "--preview", "--weeks", "1"]) == 0
    out = capsys.readouterr().out; assert "How often:" in out and "why:" in out and f.t["content_plan"] == []
    P.main(["--site", "s1", "--no-ai", "--weeks", "1"]); pid = _saved(f)[0]["id"]
    assert P.main(["--site", "s1", "--approve", str(pid)]) == 0 and "content idea id" in capsys.readouterr().out
    P.main(["--site", "s1", "--skip", str(_saved(f)[1]["id"]), "--reason", "later"])
    assert _saved(f)[1]["status"] == "skipped"

def test_cli_json(env, capsys):
    env(); P.main(["--site", "s1", "--no-ai", "--preview", "--json", "--weeks", "1"]); d = json.loads(capsys.readouterr().out); assert d["items"] and d["frequency"]["per_week"] == 3

def test_non_medical_site_has_no_daily_cap_one(env):
    env(site={"profile": "retail", "reviewer_required": False}, settings={"posts_per_day_cap": 2, "max_posts_per_week": 10, "review_capacity_per_week": 10})
    assert P.build("s1", 1, TODAY, use_llm=False)["frequency"]["per_week"] == 10 and not P.medical({"profile": "retail", "niche": "shoes"})
