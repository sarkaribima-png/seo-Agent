"""Real Semrush exports that were opened in Excel and re-saved (UTF-16 bytes cut into quoted cells). Must be repaired, not rejected."""
import os, pytest
from seo_agent import ingest
F = os.path.join(os.path.dirname(__file__), "fixtures", "ingest_real")
def rd(n): return open(os.path.join(F, n), "rb").read()

def test_mangled_pages_are_repaired():
    r = ingest.parse_file(rd("semrush_excel_mangled_pages.csv"), "x.csv")
    assert r.kind == "pages" and len(r.rows) == 30 and not r.rejected
    assert r.rows[0]["url"].startswith("https://") and isinstance(r.rows[0]["traffic"], int)

def test_mangled_keywords_are_repaired():
    r = ingest.parse_file(rd("semrush_excel_mangled_keywords.csv"), "x.csv")
    assert r.kind == "keywords" and len(r.rows) >= 20
    assert r.rows[0]["keyword"] and isinstance(r.rows[0]["volume"], int)

def test_history_report_gets_clear_reason():
    with pytest.raises(ingest.IngestError) as e: ingest.parse_file(rd("semrush_positions_history.csv"), "x.csv")
    assert "positions history" in str(e.value)

def test_clean_utf16_still_works():
    t = "URL\tTraffic\nhttps://a.com/x\t10\n".encode("utf-16")
    assert ingest.parse_file(t, "a.csv", kind="pages", competitor="a.com").rows[0]["traffic"] == 10
