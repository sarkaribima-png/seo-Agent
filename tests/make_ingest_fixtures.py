"""Regenerates tests/fixtures/ingest/*. Column names copy what each tool really exports. Data is invented sample data."""
import os, csv, io
import openpyxl
D = os.path.join(os.path.dirname(__file__), "fixtures", "ingest"); os.makedirs(D, exist_ok=True)

def w(name, text, enc="utf-8"):
    with open(os.path.join(D, name), "wb") as f: f.write(text.encode(enc))
def tsv(rows): return "\n".join("\t".join(r) for r in rows) + "\n"
def csvt(rows, d=","):
    b = io.StringIO(); csv.writer(b, delimiter=d, lineterminator="\n").writerows(rows); return b.getvalue()

# Ahrefs: UTF-16 tab separated "Top pages" and "Organic keywords"
w("ahrefs_top_pages.csv", "﻿" + tsv([
 ["URL", "Current traffic", "Current # of keywords", "Current top keyword", "Current top keyword: Volume", "Current top keyword: Position", "Page type"],
 ["https://www.example-clinic.com/knee-pain-causes/", "1,250", "310", "knee pain causes", "8,100", "2", "Blog"],
 ["https://www.example-clinic.com/acl-surgery-cost/", "980", "120", "acl surgery cost", "2,400", "3", "Service"],
 ["https://www.example-clinic.com/acl-surgery-cost", "700", "100", "acl surgery cost", "2,400", "5", "Service"],
 ["not a url", "10", "1", "x", "10", "1", ""]]), "utf-16")
w("ahrefs_organic_keywords.csv", "﻿" + csvt([
 ["Keyword", "Volume", "KD", "CPC", "Current position", "Current organic traffic", "Current URL", "Branded", "Informational", "Commercial", "Transactional", "SERP features"],
 ["knee pain causes", "8100", "32", "1.20", "2", "900", "https://example-clinic.com/knee-pain-causes/", "false", "true", "false", "false", "Featured snippet, People also ask"],
 ["example clinic knee", "300", "5", "0.5", "1", "200", "https://example-clinic.com/", "true", "false", "true", "false", ""],
 ["best knee doctor", "1,900", "44", "3.4", "7", "120", "https://example-clinic.com/doctors/", "false", "false", "true", "false", ""]]))
# Semrush
w("semrush_organic_keywords.csv", csvt([
 ["Keyword", "Position", "Previous position", "Search Volume", "Keyword Difficulty", "CPC", "URL", "Traffic", "Traffic (%)", "Traffic Cost", "Competition", "Number of Results", "Trends", "Timestamp", "SERP Features by Keyword", "Keyword Intents", "Position Type"],
 ["Hip Replacement Recovery", "4", "6", "5400", "51", "2.3", "https://www.ortho-example.org/hip-recovery", "420", "3.1", "900", "0.4", "12000000", "1,1,1", "2026-11-01", "Featured snippet", "informational", "Organic"],
 ["hip  replacement recovery", "3", "4", "5400", "51", "2.3", "https://www.ortho-example.org/hip-recovery", "510", "3.8", "1100", "0.4", "12000000", "1,1,1", "2026-11-01", "", "informational", "Organic"],
 ["hip replacement cost", "n/a", "", "3.2K", "61%", "4.1", "https://www.ortho-example.org/cost", "80", "0.6", "300", "0.5", "800000", "", "2026-11-01", "", "commercial, transactional", "Organic"],
 ["=SUM(A1)", "1", "1", "10", "5", "0", "", "1", "0", "0", "0", "0", "", "", "", "informational", "Organic"],
 ["bad position kw", "abc", "", "10", "5", "0", "", "1", "0", "0", "0", "0", "", "", "", "", "Organic"]]))
w("semrush_top_pages.csv", csvt([
 ["URL", "Traffic", "Traffic %", "Number of Keywords"],
 ["https://www.ortho-example.org/hip-recovery", "12.4K", "8.2", "540"],
 ["https://www.ortho-example.org/cost", "1.2K", "0.8", "90"],
 ["https://www.ortho-example.org/", "0", "0", "3"]]))
# Moz Keyword Explorer
w("moz_keyword_explorer.csv", csvt([
 ["Keyword", "Monthly Volume", "Difficulty", "Organic CTR", "Priority"],
 ["spine surgery recovery", "1.7k-2.9k", "48", "62%", "55"],
 ["spinal fusion risks", "501-850", "39", "70%", "61"],
 ["scoliosis brace", "<10", "12", "", "20"]]))
w("moz_top_pages.csv", csvt([
 ["URL", "Page Authority", "Linking Domains", "Estimated Traffic"],
 ["https://spine-example.com/recovery/", "41", "88", "2,100"],
 ["https://spine-example.com/fusion/", "35", "40", "900"]]))
# Google Search Console (with a title preamble, as pasted from a report)
w("gsc_queries.csv", csvt([
 ["Top queries", "Clicks", "Impressions", "CTR", "Position"],
 ["knee replacement age", "340", "9,800", "3.5%", "6.2"],
 ["acl tear symptoms", "120", "4,000", "3%", "9.8"]]))
w("gsc_pages.csv", "Performance on Search results\nDate range: Last 3 months\n\n" + csvt([
 ["Top pages", "Clicks", "Impressions", "CTR", "Position"],
 ["https://example-hospital.com/knee/", "1,020", "30000", "3.4%", "7.1"],
 ["https://example-hospital.com/acl/", "800", "22000", "3.6%", "8.4"]]))
# Ubersuggest (xlsx)
def xlsx(name, rows):
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = "Export"
    for r in rows: ws.append(r)
    wb.save(os.path.join(D, name))
xlsx("ubersuggest_keywords.xlsx", [
 ["Keyword", "Volume", "CPC", "Paid Difficulty (PD)", "SEO Difficulty (SD)"],
 ["shoulder pain at night", 12100, 1.8, 14, 41],
 ["rotator cuff tear", "6.6K", 2.1, 20, 55],
 ["frozen shoulder treatment", 3600, 3.0, 25, 47]])
xlsx("ubersuggest_top_pages.xlsx", [
 ["URL", "Est. Visits", "Backlinks"],
 ["https://shoulder-example.com/frozen-shoulder", 3100, 55],
 ["https://shoulder-example.com/rotator-cuff", "2.2K", 40]])
# Generic: semicolon, European numbers, own header names
w("generic_semicolon.csv", csvt([
 ["Search phrase", "Monthly searches", "Rank", "Landing page"],
 ["varicose vein treatment", "2.400", "5", "vein-example.com/treatment"],
 ["vein doctor near me", "1.600", "12", "/vein-doctor/"]], ";"), "cp1252")
# Broken files
w("bad_no_keyword_column.csv", csvt([["Search Volume", "Difficulty", "Foo"], ["10", "1", "x"]]))
w("bad_empty.csv", "")
w("bad_headers_only.csv", csvt([["Keyword", "Volume"]]))
w("bad_all_rows_invalid.csv", csvt([["URL", "Traffic"], ["nothing", "5"], ["also bad", "6"]]))
w("bad_cannot_tell_kind.csv", csvt([["Foo", "Bar", "Baz"], ["1", "2", "3"]]))
with open(os.path.join(D, "bad_not_excel.xlsx"), "wb") as f: f.write(b"this is not really an xlsx")
print("fixtures written to", D)
