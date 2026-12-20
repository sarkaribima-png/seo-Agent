"""Shared by test_ingest.py and the TypeScript parity check: how each fixture is parsed (competitor given where the file has no URLs)."""
import os, json, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from seo_agent.ingest import parse_file, IngestError
FIX = os.path.join(os.path.dirname(__file__), "fixtures", "ingest")
COMP = {"gsc_queries.csv": "example-hospital.com", "moz_keyword_explorer.csv": "spine-example.com", "ubersuggest_keywords.xlsx": "shoulder-example.com",
        "generic_semicolon.csv": "vein-example.com"}
def summarize(name):
    data = open(os.path.join(FIX, name), "rb").read()
    try: r = parse_file(data, name, None, COMP.get(name))
    except IngestError as e: return {"error": str(e)}
    return {"kind": r.kind, "source_tool": r.source_tool, "competitor": r.competitor, "mapping": r.mapping, "rows": r.rows,
            "rejected": [{"line": x["line"], "reason": x["reason"]} for x in r.rejected], "duplicates": r.duplicates, "status": r.status,
            "reason": r.reason, "warnings": r.warnings}
def all_summaries(): return {n: summarize(n) for n in sorted(os.listdir(FIX)) if n != "expected.json"}
if __name__ == "__main__":
    json.dump(all_summaries(), open(os.path.join(FIX, "expected.json"), "w"), indent=1, ensure_ascii=False, sort_keys=True); print("written")
