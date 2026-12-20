import os, sys, json
import pytest
sys.path.insert(0, os.path.dirname(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from seo_agent import ingest
from seo_agent.ingest import parse_file, parse_number, IngestError, normalise_url, norm_header, save, ingest_file
from golden_ingest import FIX, COMP, summarize, all_summaries


def P(name, **kw):
    return parse_file(open(os.path.join(FIX, name), "rb").read(), name, kw.get("kind"), kw.get("competitor", COMP.get(name)))


# ------------------------------------------------ one real-shaped export per tool
@pytest.mark.parametrize("name,kind,tool,ok,bad", [
    ("ahrefs_top_pages.csv", "pages", "ahrefs", 2, 1),
    ("ahrefs_organic_keywords.csv", "keywords", "ahrefs", 3, 0),
    ("semrush_top_pages.csv", "pages", "semrush", 3, 0),
    ("semrush_organic_keywords.csv", "keywords", "semrush", 2, 2),
    ("moz_top_pages.csv", "pages", "moz", 2, 0),
    ("moz_keyword_explorer.csv", "keywords", "moz", 3, 0),
    ("gsc_pages.csv", "pages", "gsc", 2, 0),
    ("gsc_queries.csv", "keywords", "gsc", 2, 0),
    ("ubersuggest_top_pages.xlsx", "pages", "ubersuggest", 2, 0),
    ("ubersuggest_keywords.xlsx", "keywords", "ubersuggest", 3, 0),
    ("generic_semicolon.csv", "keywords", "generic", 2, 0),
])
def test_each_tool(name, kind, tool, ok, bad):
    r = P(name)
    assert (r.kind, r.source_tool, r.rows_ok, r.rows_bad) == (kind, tool, ok, bad), r.rejected


def test_ahrefs_utf16_tab_and_numbers():
    r = P("ahrefs_top_pages.csv")
    a = r.rows[0]
    assert a["url"] == "https://www.example-clinic.com/knee-pain-causes/" and a["traffic"] == 1250 and a["top_kw_volume"] == 8100
    assert a["competitor"] == a["competitor_domain"] == "example-clinic.com" and a["source_tool"] == "ahrefs"
    assert r.duplicates == 1 and r.rows[1]["traffic"] == 980          # trailing-slash twin merged, higher traffic kept


def test_semrush_keywords_cleaning():
    r = P("semrush_organic_keywords.csv")
    k = {x["keyword"]: x for x in r.rows}
    assert k["hip replacement recovery"]["position"] == 3 and r.duplicates == 1          # spacing/case twin merged, better rank kept
    c = k["hip replacement cost"]
    assert c["volume"] == 3200 and c["difficulty"] == 61 and c["position"] is None and c["transactional"] and c["commercial"]
    reasons = " | ".join(x["reason"] for x in r.rejected)
    assert "spreadsheet formula" in reasons and "Position: 'abc' is not a number" in reasons


def test_moz_ranges_and_missing_values():
    k = {x["keyword"]: x for x in P("moz_keyword_explorer.csv").rows}
    assert k["spine surgery recovery"]["volume"] == 1700 and k["spinal fusion risks"]["volume"] == 501 and k["scoliosis brace"]["volume"] == 10
    assert k["scoliosis brace"]["position"] is None and k["scoliosis brace"]["traffic"] is None   # never invented


def test_gsc_preamble_header_found_and_clicks_are_traffic():
    r = P("gsc_pages.csv")
    assert r.header_line == 4 and r.rows[0]["traffic"] == 1020
    q = {x["keyword"]: x for x in P("gsc_queries.csv").rows}
    assert q["knee replacement age"]["position"] == 6.2 and q["knee replacement age"]["traffic"] == 340


def test_xlsx_numbers_and_suffix():
    k = {x["keyword"]: x for x in P("ubersuggest_keywords.xlsx").rows}
    assert k["rotator cuff tear"]["volume"] == 6600 and k["shoulder pain at night"]["difficulty"] == 41 and k["shoulder pain at night"]["volume"] == 12100
    assert {x["url"]: x["traffic"] for x in P("ubersuggest_top_pages.xlsx").rows}["https://shoulder-example.com/rotator-cuff"] == 2200


def test_generic_semicolon_european_and_relative_url():
    r = P("generic_semicolon.csv")
    assert r.mapping["keyword"] == "Search phrase" and r.mapping["volume"] == "Monthly searches"
    assert r.rows[0]["volume"] == 2400 and r.rows[1]["url"] == "https://vein-example.com/vein-doctor/"


def test_branded_and_intent_inference():
    k = {x["keyword"]: x for x in P("ahrefs_organic_keywords.csv").rows}
    assert k["example clinic knee"]["branded"] is True and k["knee pain causes"]["branded"] is False
    r = P("moz_keyword_explorer.csv")
    assert all(x["branded"] is False for x in r.rows)
    assert any(x["informational"] or x["commercial"] for x in r.rows)    # nothing is hidden from the idea builder


# ------------------------------------------------ number cleaning
@pytest.mark.parametrize("raw,want", [
    ("1,234", 1234), ("1.2K", 1200), ("3.4m", 3400000), ("1,2K", 1200), ("12%", 12), ("<10", 10), ("1.7k-2.9k", 1700), ("501-850", 501),
    ("$1,200.50", 1200.5), ("1.234.567", 1234567), ("1,234.56", 1234.56), ("1.234,56", 1234.56), ("2,5", 2.5), ("0", 0), ("  42 ", 42),
    ("n/a", None), ("-", None), ("", None), ("—", None), (None, None), (7, 7), (3.5, 3.5), ("1 234", 1234)])
def test_parse_number(raw, want):
    assert parse_number(raw) == (want, None)


@pytest.mark.parametrize("raw", ["abc", "12abc", "1.2.3x", "NaN%x", "K"])
def test_parse_number_rejects(raw):
    v, e = parse_number(raw)
    assert v is None and "is not a number" in e


def test_parse_number_euro_dot_thousands():
    assert parse_number("2.400", euro=True) == (2400, None) and parse_number("2.400") == (2.4, None)


# ------------------------------------------------ urls, headers
@pytest.mark.parametrize("raw,comp,want", [
    ("https://www.Example.com/A/?utm_source=x&id=2#frag", "", "https://www.example.com/A/?id=2"),
    ("example.com/page", "", "https://example.com/page"), ("//cdn.example.com/x", "", "https://cdn.example.com/x"),
    ("/blog/x", "example.com", "https://example.com/blog/x"), ("https://example.com", "", "https://example.com/")])
def test_normalise_url(raw, comp, want):
    assert normalise_url(raw, comp) == (want, None)


@pytest.mark.parametrize("raw", ["", "hello world", "ftp://example.com/x", "/only/path", "javascript:alert(1)", "justtext", "https://nodot/x"])
def test_normalise_url_rejects(raw):
    assert normalise_url(raw, "")[0] is None


def test_norm_header():
    assert norm_header("Current # of keywords") == "current number of keywords"
    assert norm_header("SEO Difficulty (SD)") == "seo difficulty" and norm_header("Traffic (%)") == "traffic percent"


def test_typo_tolerant_columns():
    d = b"Keywrd,Volum,Postion\nknee pain,100,3\n"
    r = parse_file(d, "x.csv", "keywords", "example.com")
    assert r.rows[0]["volume"] == 100 and r.rows[0]["position"] == 3


def test_column_override_words_in_header():
    r = parse_file(b"Target Keyword,Search Volume\nknee pain,100\n", "x.csv", None, "example.com")
    assert r.kind == "keywords" and r.rows[0]["keyword"] == "knee pain"


def test_top_keyword_column_is_not_the_keyword_column():
    d = b"URL,Current top keyword,Current traffic\nhttps://a.com/x,knee pain,5\n"
    r = parse_file(d, "x.csv")
    assert r.kind == "pages" and "keyword" not in r.mapping and r.rows[0]["top_keyword"] == "knee pain"


# ------------------------------------------------ plain-English errors
def err(name_or_bytes, filename="x.csv", **kw):
    d = open(os.path.join(FIX, name_or_bytes), "rb").read() if isinstance(name_or_bytes, str) else name_or_bytes
    with pytest.raises(IngestError) as e: parse_file(d, filename if isinstance(name_or_bytes, bytes) else name_or_bytes, kw.get("kind"), kw.get("competitor"))
    return str(e.value)


def test_error_missing_keyword_column_lists_what_we_saw():
    m = err("bad_no_keyword_column.csv")
    assert m.startswith("Column for keyword not found — we saw: Search Volume, Difficulty, Foo")


def test_error_forced_kind_missing_column():
    m = err(b"Foo,Bar\n1,2\n", kind="keywords", competitor="a.com")
    assert m.startswith("Column for keyword not found — we saw: Foo, Bar")
    assert err(b"Foo,Bar\n1,2\n", kind="pages").startswith("Column for url not found — we saw: Foo, Bar")


def test_error_cases():
    assert "empty" in err("bad_empty.csv")
    assert "no data rows" in err("bad_headers_only.csv")
    assert "could not tell" in err("bad_cannot_tell_kind.csv") and "Foo, Bar, Baz" in err("bad_cannot_tell_kind.csv")
    assert "damaged" in err("bad_not_excel.xlsx")
    assert "old Excel" in err(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1xxxx", "a.xls")
    assert "cannot be read" in err(b"%PDF-1.4 ...", "a.pdf")
    assert "Tell us which competitor" in err("moz_keyword_explorer.csv")
    assert "does not look like a domain" in err(b"Keyword,Volume\na,1\n", competitor="not a domain")
    assert "too large" in err(b"a" * (ingest.MAX_BYTES + 1))
    assert "looks like top keywords" in err(b"Keyword,Volume,Position\na,1,2\n", kind="pages", competitor="a.com")


def test_row_limit(monkeypatch):
    monkeypatch.setattr(ingest, "MAX_ROWS", 3)
    assert "limit is 3" in err(b"Keyword\na\nb\nc\nd\n", kind="keywords", competitor="a.com")


def test_all_rows_invalid_is_failed_with_reason():
    r = P("bad_all_rows_invalid.csv")
    assert r.status == "failed" and r.reason.startswith("No usable rows") and "not a web address" in r.reason


def test_totals_and_blank_rows_ignored():
    r = parse_file(b"Keyword,Volume\nknee pain,10\n\n,\nTotal,10\n", "x.csv", "keywords", "a.com")
    assert r.rows_ok == 1 and r.rows_bad == 0


def test_row_validation_ranges():
    r = parse_file(b"Keyword,Volume,KD,Position\na b,-5,10,1\nc d,5,150,1\ne f,5,10,2000\ng h,5,10,0\ni j,5,10,0.5\n", "x.csv", "keywords", "a.com")
    assert [x["line"] for x in r.rejected] == [2, 3, 4, 6] and r.rows_ok == 1 and r.rows[0]["position"] is None


def test_golden_matches_committed():
    exp = json.load(open(os.path.join(FIX, "expected.json")))
    assert json.loads(json.dumps(all_summaries(), sort_keys=True)) == exp


# ------------------------------------------------ saving
class FakeSB:
    def __init__(self, fail=False): self.t = {}; self.fail = fail; self.n = 0
    def insert(self, t, rows):
        out = []
        for r in rows: self.n += 1; r = dict(r, id=self.n); self.t.setdefault(t, []).append(r); out.append(r)
        return out
    def upsert(self, t, rows, on, chunk=1000):
        if self.fail: raise RuntimeError("connection refused")
        self.t.setdefault(t, []).extend(rows); self.on = on
    def update(self, t, match, data):
        for r in self.t[t]:
            if all(r.get(k) == v for k, v in match.items()): r.update(data)


def test_save_partial_writes_rows_and_upload_record():
    sb = FakeSB(); up = ingest_file(sb, "s1", os.path.join(FIX, "semrush_organic_keywords.csv"))
    assert up["status"] == "partial" and up["rows_ok"] == 2 and up["rows_bad"] == 2 and "2 rows skipped" in up["reason"]
    rec = sb.t["competitor_uploads"][0]
    assert rec["kind"] == "keywords" and rec["source_tool"] == "semrush" and rec["filename"] == "semrush_organic_keywords.csv" and rec["rows_ok"] == 2
    rows = sb.t["competitor_keywords"]
    assert all(r["site_id"] == "s1" and r["upload_id"] == rec["id"] and r["competitor"] == "ortho-example.org" for r in rows) and sb.on == "site_id,competitor,keyword"
    assert len({tuple(sorted(r)) for r in rows}) == 1        # uniform keys: required for bulk upsert


def test_save_pages_target():
    sb = FakeSB(); ingest_file(sb, "s1", os.path.join(FIX, "semrush_top_pages.csv"))
    assert sb.on == "site_id,competitor,url" and len(sb.t["competitor_pages"]) == 3 and sb.t["competitor_uploads"][0]["status"] == "done"


def test_save_failure_is_stored_with_plain_reason():
    sb = FakeSB(); up = ingest_file(sb, "s1", os.path.join(FIX, "bad_no_keyword_column.csv"))
    assert up["status"] == "failed" and up["reason"].startswith("Column for keyword not found") and "competitor_keywords" not in sb.t
    sb = FakeSB(); up = ingest_file(sb, "s1", "/nonexistent/file.csv")
    assert up["status"] == "failed" and "could not open" in up["reason"]


def test_save_database_error_marks_failed_not_crash():
    sb = FakeSB(fail=True); up = ingest_file(sb, "s1", os.path.join(FIX, "semrush_top_pages.csv"))
    assert up["status"] == "failed" and up["reason"] and "RuntimeError" not in up["reason"] and "Traceback" not in up["reason"]
    assert sb.t["competitor_uploads"][0]["status"] == "failed"
