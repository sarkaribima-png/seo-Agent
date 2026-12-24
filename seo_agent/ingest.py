"""Competitor data import: read a CSV / TSV / XLSX export from ANY SEO tool (Semrush, Ahrefs, Moz, Search Console,
Ubersuggest, or a plain file) and turn it into clean competitor_pages / competitor_keywords rows.

    result = parse_file(data_bytes, "semrush_keywords.csv", kind=None, competitor="example.com")
    result.rows, result.rejected, result.errors ... ; save(sb, site_id, filename, result)

Rules (the dashboard copy in lib/ingest.ts mirrors these exactly, tests/ingest_vectors check both):
  * No outside libraries. XLSX is read with zipfile + xml.
  * Header row is found even under a preamble; columns are matched by name (exact alias, then typo-tolerant, then keyword rule).
  * Numbers: 1,234  1.2K  3.4M  12%  <10  1.7k-2.9k (lower end)  n/a  -  all handled; anything else is rejected with the reason.
  * Never invents data: a value that is not in the file stays empty (None).
  * Problems are plain English and say what we saw and what to do.
"""
import csv, io, re, zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import dataclass, field
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

MAX_BYTES = 25 * 1024 * 1024
MAX_ROWS = 50000
MAX_UNPACKED = 120 * 1024 * 1024
HEADER_SCAN = 25
MARKET = ("India", "IN")        # the country the sites sell in (name, code). Rows a file marks as another country are left out.
FUZZY_MIN = 0.8

# ---------------------------------------------------------------- aliases (normalised header text)
ALIASES = {
    "pages": {
        "url": ["url", "page url", "page", "pages", "top pages", "top page", "landing page", "address", "link", "target url",
                "ranking url", "current url", "page address"],
        "traffic": ["current traffic", "traffic", "organic traffic", "est traffic", "estimated traffic", "est visits",
                    "est monthly visits", "estimated monthly visits", "monthly visits", "visits", "clicks", "monthly traffic",
                    "estimated organic traffic", "sessions"],
        "keywords_count": ["current number of keywords", "number of keywords", "keywords", "organic keywords", "total keywords",
                           "keywords count", "ranking keywords", "number of ranking keywords", "number of keywords ranking"],
        "top_keyword": ["current top keyword", "top keyword", "main keyword", "primary keyword"],
        "top_kw_volume": ["current top keyword volume", "top keyword volume", "top keyword search volume"],
        "top_kw_position": ["current top keyword position", "top keyword position"],
        "page_type": ["page type", "type"],
        "country": ["current top keyword country", "top keyword country"],
    },
    "keywords": {
        "keyword": ["keyword", "query", "queries", "top queries", "top query", "search term", "search terms", "keyword phrase",
                    "phrase", "term", "keywords"],
        "volume": ["top location s volume", "volume", "search volume", "monthly volume", "monthly search volume", "avg monthly searches",
                   "monthly searches", "searches", "sv"],
        "difficulty": ["kd", "keyword difficulty", "difficulty", "seo difficulty", "sd", "kd percent", "organic difficulty",
                       "difficulty score", "keyword difficulty percent"],
        "position": ["current position", "position", "rank", "ranking", "average position", "avg position", "avg rank",
                     "current rank", "pos", "current average position"],
        "url": ["current url", "url", "ranking url", "page", "landing page", "page url", "top page"],
        "traffic": ["top location s traffic", "current organic traffic", "traffic", "organic traffic", "clicks", "est traffic", "estimated traffic"],
        "cpc": ["cpc", "cost per click"],
        "branded": ["branded"], "informational": ["informational"], "commercial": ["commercial"], "transactional": ["transactional"],
        "intent": ["keyword intents", "keyword intent", "intent", "search intent", "intents"],
        "serp_features": ["serp features", "serp features by keyword"],
        "country": ["country", "country code", "top location code", "top location"],
        "locations": ["current locations"],
    },
}
REQUIRED = {"pages": ["url"], "keywords": ["keyword"]}
STRONG_KEYWORD = {"keyword", "query", "queries", "top queries", "top query", "search term", "search terms", "keyword phrase"}
PAGES_ONLY = {"current top keyword", "top keyword", "number of keywords", "current number of keywords", "page type", "top pages", "top page"}
URL_HEADS = {"url", "page url", "page", "pages", "landing page", "current url", "address", "ranking url", "target url"}
NEG_TOKENS = {"top", "number", "count", "volume", "difficulty", "position", "rank", "intent", "intents", "traffic", "of", "cpc",
              "type", "branded", "current"}
LABEL = {"url": "page web address (URL)", "keyword": "keyword"}
NULLS = {"", "-", "–", "—", "n/a", "na", "n.a.", "#n/a", "null", "none", "nan", "--", "?", "not available", "unknown"}


class IngestError(Exception):
    """A whole-file problem. str(e) is plain English and safe to show the owner."""


@dataclass
class IngestResult:
    kind: str = ""
    source_tool: str = "generic"
    competitor: str = ""
    mapping: dict = field(default_factory=dict)     # field -> header text in the file
    columns_seen: list = field(default_factory=list)
    rows: list = field(default_factory=list)        # clean rows ready for the database
    rejected: list = field(default_factory=list)    # [{"line": n, "reason": "...", "value": "..."}]
    duplicates: int = 0
    warnings: list = field(default_factory=list)
    total_rows: int = 0
    header_line: int = 1
    other_country: int = 0                          # rows left out because the file says they are for another country

    @property
    def rows_ok(self): return len(self.rows)
    @property
    def rows_bad(self): return len(self.rejected)
    @property
    def status(self):
        if not self.rows: return "failed"
        return "partial" if self.rejected else "done"
    @property
    def reason(self):
        if not self.rows:
            return "No usable rows. " + (self.rejected[0]["reason"] if self.rejected else "The file has a header but no data rows.")
        parts = []
        if self.rejected:
            c = Counter(re.sub(r"'[^']*'", "'…'", r["reason"]) for r in self.rejected)
            parts.append(f"{len(self.rejected)} rows skipped: " + "; ".join(f"{n} x {t}" for t, n in c.most_common(3)))
        if self.duplicates: parts.append(f"{self.duplicates} repeated rows merged")
        if self.other_country: parts.append(f"{self.other_country} rows for other countries left out")
        return ". ".join(parts)


# ---------------------------------------------------------------- text helpers
def norm_header(h):
    h = str(h or "").replace(" ", " ").replace("﻿", "").lower()
    h = h.replace("(%)", " percent ").replace("%", " percent ").replace("#", " number ")
    h = re.sub(r"\([^)]*\)", " ", h)
    h = re.sub(r"[^a-z0-9]+", " ", h)
    return h.strip()


def similarity(a, b):
    """1 - edit distance / longer length (own implementation so Python and the dashboard agree)."""
    if a == b: return 1.0
    if not a or not b: return 0.0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return 1 - prev[-1] / max(len(a), len(b))


# ---------------------------------------------------------------- numbers
_SUFFIX = {"k": 1e3, "m": 1e6, "b": 1e9}


def parse_number(v, euro=False):
    """-> (value or None, error or None). Blank / n/a -> (None, None)."""
    if v is None: return None, None
    if isinstance(v, bool): return None, f"'{v}' is not a number"
    if isinstance(v, (int, float)): return (v, None) if v == v and abs(v) != float("inf") else (None, "not a number")
    raw = str(v).strip()
    s = raw.replace(" ", "").replace(" ", "")
    if s.lower() in NULLS: return None, None
    s = re.sub(r"^[<>~≈≥≤]+", "", s)
    s = re.sub(r"[$€£₹¥]", "", s)
    s = s.rstrip("%")
    m = re.match(r"^([0-9][0-9.,]*[kmb]?)[-–—]([0-9][0-9.,]*[kmb]?)$", s, re.I)   # range 1.7k-2.9k -> lower end
    if m: s = m.group(1)
    mult = 1.0
    if s and s[-1].lower() in _SUFFIX and len(s) > 1: mult = _SUFFIX[s[-1].lower()]; s = s[:-1]
    neg = s.startswith("-")
    if neg: s = s[1:]
    if not re.match(r"^[0-9][0-9.,]*$|^[.,][0-9]+$", s): return None, f"'{raw}' is not a number"
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(dec, ".")
    elif "," in s:
        s = s.replace(",", "") if re.match(r"^\d{1,3}(,\d{3})+$", s) else s.replace(",", ".", 1) if s.count(",") == 1 else s.replace(",", "")
    elif euro and re.match(r"^\d{1,3}\.\d{3}$", s): s = s.replace(".", "")    # ';' files are usually European: 2.400 = 2400
    elif s.count(".") > 1:
        if re.match(r"^\d{1,3}(\.\d{3})+$", s): s = s.replace(".", "")
        else: return None, f"'{raw}' is not a number"
    try: n = float(s) * mult
    except ValueError: return None, f"'{raw}' is not a number"
    n = -n if neg else n
    n = round(n, 4)
    return (int(n) if n == int(n) else n), None


def truthy(v):
    return str(v or "").strip().lower() in ("true", "yes", "y", "1", "t")


# ---------------------------------------------------------------- reading files
def _unmangle(data):
    """Repair a UTF-16 export that was opened in a spreadsheet and re-saved as CSV: the BOM became U+FFFD bytes,
    the line was cut into cells at every comma byte (each cell quoted, inner quotes doubled) and NUL bytes were kept.
    We read the bytes as latin-1 CSV, join the cells back with commas and decode the result as UTF-16LE."""
    if data[:1] != b'"' or b"\x00" not in data[:400]: return None
    out = []
    for i, row in enumerate(csv.reader(io.StringIO(data.decode("latin-1"), newline=""))):
        if not row: continue
        raw = b",".join(c.encode("latin-1") for c in row)
        if i > 0 and raw[:1] == b"\x00": raw = raw[1:]
        while raw[:3] == b"\xef\xbf\xbd": raw = raw[3:]
        if len(raw) % 2: raw = raw[:-1]
        out.append(raw.decode("utf-16-le", errors="replace"))
    return "\n".join(out) if out else None


def _decode(data):
    fixed = _unmangle(data)
    if fixed is not None: return fixed
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"): return data.decode("utf-16", errors="replace")
    if data[:3] == b"\xef\xbb\xbf": return data[3:].decode("utf-8", errors="replace")
    if len(data) > 4 and data[1:2] == b"\x00" and data[3:4] == b"\x00": return data.decode("utf-16le", errors="replace")
    try: return data.decode("utf-8")
    except UnicodeDecodeError: return data.decode("cp1252", errors="replace")


def _split_delimited(text):
    text = text.replace("\x00", "").lstrip("﻿")
    lines = [l for l in text.splitlines()[:30] if l.strip()]
    if lines and re.match(r"^sep=.$", lines[0].strip(), re.I):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        lines = lines[1:]
    best, bn = ",", 0
    for d in [",", "\t", ";", "|"]:
        n = sum(l.count(d) for l in lines)
        if n > bn: best, bn = d, n
    return [row for row in csv.reader(io.StringIO(text, newline=""), delimiter=best)], best == ";"


def _col_index(ref):
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0): n = n * 26 + ord(ch) - 64
    return n - 1


def _xlsx_rows(data):
    try: z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile: raise IngestError("This file looks damaged or is not a real Excel file. Open it in Excel and save it again as .xlsx or .csv.")
    names = set(z.namelist())
    if "xl/workbook.xml" not in names: raise IngestError("This is not an Excel workbook. Save it again as .xlsx or .csv and upload that.")
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED: raise IngestError("This Excel file is too large once opened. Export fewer rows (for example the top 10,000) and try again.")
    strings = []
    if "xl/sharedStrings.xml" in names:
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns):
            strings.append("".join(t.text or "" for t in si.iter("{%s}t" % ns["m"])))
    sheets = sorted((n for n in names if re.match(r"xl/worksheets/sheet\d+\.xml$", n)), key=lambda n: int(re.findall(r"\d+", n)[0]))
    if not sheets: raise IngestError("The Excel file has no sheets with data.")
    best = []
    for sn in sheets:
        out = []
        for row in ET.fromstring(z.read(sn)).iter("{%s}row" % ns["m"]):
            cells = {}
            for c in row.findall("m:c", ns):
                t = c.get("t"); v = c.find("m:v", ns)
                if t == "inlineStr": val = "".join(x.text or "" for x in c.iter("{%s}t" % ns["m"]))
                elif v is None or v.text is None: val = ""
                elif t == "s": val = strings[int(v.text)] if int(v.text) < len(strings) else ""
                elif t == "b": val = "TRUE" if v.text == "1" else "FALSE"
                elif t in (None, "n"):
                    try: f = float(v.text); val = str(int(f)) if f == int(f) and abs(f) < 1e15 else repr(f)
                    except ValueError: val = v.text
                else: val = v.text
                ref = c.get("r")
                if ref: cells[_col_index(ref)] = val
            if cells:
                width = max(cells) + 1
                out.append([cells.get(i, "") for i in range(width)])
            else: out.append([])
        if sum(1 for r in out if any(x.strip() for x in r)) > sum(1 for r in best if any(x.strip() for x in r)): best = out
        if len(best) > 1: break    # first sheet with real data wins
    return best


def read_table(data, filename=""):
    if not data: raise IngestError("The file is empty. Export the report again and make sure it downloads completely.")
    if len(data) > MAX_BYTES: raise IngestError(f"The file is too large ({len(data)//1024//1024} MB). Keep it under {MAX_BYTES//1024//1024} MB, for example the top 10,000 rows.")
    low = (filename or "").lower()
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" or low.endswith(".xls") and data[:2] != b"PK":
        raise IngestError("This is an old Excel (.xls) file. Open it and use Save As .xlsx or .csv, then upload that.")
    euro = False
    if data[:2] == b"PK" or low.endswith(".xlsx"): rows = _xlsx_rows(data)
    elif data[:4] == b"%PDF" or low.endswith((".pdf", ".docx", ".png", ".jpg", ".jpeg", ".zip")):
        raise IngestError("This kind of file cannot be read. Please upload the CSV or Excel export from your SEO tool.")
    else: rows, euro = _split_delimited(_decode(data))
    return [[("" if c is None else str(c)).strip() for c in r] for r in rows], euro


# ---------------------------------------------------------------- column mapping
def find_header_row(rows):
    best, score = 0, -1
    allal = {a for k in ALIASES.values() for v in k.values() for a in v}
    first = next((i for i, r in enumerate(rows) if any(c for c in r)), 0)
    for i, r in enumerate(rows[:HEADER_SCAN]):
        s = len({norm_header(c) for c in r if norm_header(c) in allal})
        if s > score: best, score = i, s
    return best if score >= 2 else first


def _kwish(h):
    t = set(h.split())
    return h in STRONG_KEYWORD or bool(t & {"keyword", "query", "queries", "phrase", "term", "terms"} and not (t & NEG_TOKENS))


def detect_kind(heads):
    """'keywords' | 'pages' | '' (unknown). A keyword-looking column wins over a URL column (Semrush keyword files carry URLs too)."""
    n = {norm_header(h) for h in heads}
    if n & PAGES_ONLY - {"top page"}: return "pages"
    if any(_kwish(h) for h in n): return "keywords"
    if n & URL_HEADS: return "pages"
    if "keywords" in n: return "keywords"
    kwm = {a for f in ("volume", "difficulty", "position", "cpc", "intent") for a in ALIASES["keywords"][f]}
    pgm = set(ALIASES["pages"]["traffic"]) | set(ALIASES["pages"]["keywords_count"])
    if n & kwm: return "keywords"       # looks like a keyword report whose keyword column is missing: ask for it by name
    if n & pgm: return "pages"
    return ""


def map_columns(heads, kind):
    """-> {field: index}. Exact alias first, then typo-tolerant, then a plain-word rule for the required column."""
    normed = [norm_header(h) for h in heads]; used = set(); out = {}
    spec = ALIASES[kind]
    for f, als in spec.items():                      # 1. exact, alias order = priority
        for a in als:
            idx = next((i for i, h in enumerate(normed) if h == a and i not in used), None)
            if idx is not None: out[f] = idx; used.add(idx); break
    for f, als in spec.items():                      # 2. typo tolerant
        if f in out: continue
        best, bi = 0, None
        for i, h in enumerate(normed):
            if i in used or len(h) < 4: continue
            s = max((similarity(h, a) for a in als if len(a) >= 4), default=0)
            if s > best: best, bi = s, i
        if bi is not None and best >= FUZZY_MIN: out[f] = bi; used.add(bi)
    for f in REQUIRED[kind]:                         # 3. required column by plain words
        if f in out: continue
        words = {"keyword": {"keyword", "query", "term", "phrase"}, "url": {"url", "link", "address", "page"}}[f]
        for i, h in enumerate(normed):
            t = set(h.split())
            if i not in used and t & words and not (t & NEG_TOKENS): out[f] = i; used.add(i); break
    return out


def detect_tool(heads):
    n = {norm_header(h) for h in heads}
    sc = {
        "ahrefs": len(n & {"current top keyword", "kd", "current organic traffic", "current position", "current traffic",
                           "number of keywords", "current number of keywords", "informational", "page type", "serp features",
                           "current average position", "top location code", "current locations"}) + (2 if "current position" in n or "current traffic" in n else 0),
        "semrush": len(n & {"search volume", "keyword difficulty", "traffic percent", "traffic cost", "previous position", "position type",
                            "keyword intents", "serp features by keyword", "number of results", "number of keywords", "competition", "trends", "timestamp"}),
        "moz": len(n & {"monthly volume", "organic ctr", "priority", "page authority", "domain authority", "linking domains", "difficulty", "spam score"}),
        "gsc": len(n & {"top queries", "top pages", "clicks", "impressions", "ctr", "queries", "page"}) - (3 if n & {"volume", "search volume", "kd"} else 0),
        "ubersuggest": len(n & {"seo difficulty", "sd", "paid difficulty", "pd", "est visits", "est monthly visits", "backlinks", "domain score"}),
    }
    if "clicks" in n and "impressions" in n: sc["gsc"] += 2
    tool, top = max(sc.items(), key=lambda kv: kv[1])
    return tool if top >= 2 else "generic"


# ---------------------------------------------------------------- values
TRACKING = re.compile(r"^(utm_|gclid$|fbclid$|msclkid$|mc_|_ga$)", re.I)
HOST_OK = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")


def clean_domain(s):
    s = (s or "").strip().lower()
    s = re.sub(r"^[a-z]+://", "", s).split("/")[0].split("?")[0].split("#")[0].split(":")[0]
    return re.sub(r"^www\.", "", s)


# Export tools name the file after the site: "example.com-organic-keywords-...csv" (sometimes with an 8-character upload code in front).
FILE_DOMAIN = re.compile(r"^(?:[0-9a-f]{8}-)?(?:https?_+)?((?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+"
                         r"(?:com|net|org|info|biz|co|in|io|ai|app|me|clinic|health|care|hospital|doctor|surgery|dental|skin|hair|beauty|online|site|store|shop|uk|us|ae|au|ca|sg|my|de|fr|nz|za|pk|bd|lk|np))"
                         r"[-_. ]+(?:organic|top|pages?|keywords?|positions?|subdomains?|best|content|site|overview|ranking|semrush|ahrefs)", re.I)


def domain_from_filename(name):
    """'3bd6c79d-example.com-organic-keywords-....csv' -> 'example.com'; '' when the name does not clearly start with a website."""
    m = FILE_DOMAIN.match(re.split(r"[\\/]", name or "")[-1].strip())
    return clean_domain(m.group(1)) if m else ""


def in_market(country):
    """An empty country counts as ours: the file simply does not say."""
    c = (country or "").strip().lower()
    return not c or c in {m.lower() for m in MARKET}


def normalise_url(raw, competitor=""):
    """-> (url or None, error or None)"""
    s = (raw or "").strip().strip("\"'<> ")
    if not s: return None, "web address (URL) is empty"
    if re.search(r"\s", s): return None, f"'{raw[:60]}' is not a web address (it has spaces)"
    if s.startswith("//"): s = "https:" + s
    elif s.startswith("/"):
        if not competitor: return None, f"'{raw[:60]}' is only a path with no domain, and we do not know the competitor domain"
        s = "https://" + competitor + s
    elif not re.match(r"^[a-z][a-z0-9+.-]*://", s, re.I):
        if re.match(r"^[^/]+\.[a-z]{2,}(/|$|\?)", s, re.I): s = "https://" + s
        else: return None, f"'{raw[:60]}' is not a web address"
    try: p = urlsplit(s)
    except ValueError: return None, f"'{raw[:60]}' is not a valid web address"
    if p.scheme.lower() not in ("http", "https"): return None, f"'{raw[:60]}' is not a web page address (only http/https)"
    host = (p.hostname or "").lower()
    if not HOST_OK.match(host): return None, f"'{raw[:60]}' does not have a valid domain"
    if len(s) > 2000: return None, "web address is longer than 2000 characters"
    try: port = p.port
    except ValueError: return None, f"'{raw[:60]}' has an invalid port number"
    q = urlencode([(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if not TRACKING.match(k)])
    return urlunsplit((p.scheme.lower(), host + (f":{port}" if port and port not in (80, 443) else ""), p.path or "/", q, "")), None


def url_key(u):
    p = urlsplit(u); return re.sub(r"^www\.", "", p.netloc) + p.path.rstrip("/") + ("?" + p.query if p.query else "")


def norm_kw(k): return re.sub(r"\s+", " ", (k or "").replace(" ", " ")).strip().lower()


QUESTION = re.compile(r"^(what|why|how|when|where|who|which|can|does|do|is|are|should|will)\b|\b(guide|symptoms?|causes?|signs?|meaning|vs|difference|tips|ideas|benefits|side effects|recovery|diet)\b")
COMMERCIAL = re.compile(r"\b(best|top|cost|price|prices|cheap|affordable|near me|review|reviews|compare|vs|doctor|clinic|hospital|treatment|surgeon|specialist|service|services|consultation)\b")
TRANSACT = re.compile(r"\b(buy|order|book|appointment|booking|discount|coupon|hire|quote)\b")


def infer_intent(k):
    return {"informational": bool(QUESTION.search(k)), "commercial": bool(COMMERCIAL.search(k)), "transactional": bool(TRANSACT.search(k))}


def brand_token(domain):
    t = clean_domain(domain).split(".")[0]
    return re.sub(r"[^a-z0-9]", "", t) if len(t) >= 4 else ""


# ---------------------------------------------------------------- main entry
def parse_file(data, filename="", kind=None, competitor=None):
    """Raises IngestError for whole-file problems. Row problems go to result.rejected."""
    kind = (kind or "").strip().lower() or None
    if kind not in (None, "pages", "keywords"): raise IngestError("Choose 'top pages' or 'top keywords' for this file.")
    rows, euro = read_table(data, filename)
    if not any(any(c for c in r) for r in rows): raise IngestError("The file has no data. Export the report again and check it downloads completely.")
    hi = find_header_row(rows)
    heads = rows[hi]
    seen = [h for h in heads if h]
    if len(seen) < 1:
        raise IngestError("We could not find a header row (column names) near the top of this file. We saw: " + (", ".join(seen) or "nothing") + ". Export the report with its column names included.")
    auto = detect_kind(heads)
    if kind is None:
        kind = auto
        _h = " ".join(norm_header(h) for h in heads)
        if not kind and "date" in _h and "organic positions" in _h and "url" not in _h:
            raise IngestError("This is a 'positions history' report (counts of keywords over time). It has no pages or keywords, so it cannot be used for a content plan. In Semrush export 'Organic Research → Positions' (keywords) or 'Pages' (top pages) instead.")
        if not kind: raise IngestError("We could not tell if this is a top-pages or a top-keywords file. We saw: " + ", ".join(seen) + ". Choose the type yourself, or include a 'Keyword' or 'URL' column.")
    elif auto and auto != kind:
        nh = set(map(norm_header, heads))
        if (auto == "keywords" and kind == "pages" and not (nh & URL_HEADS)) or (auto == "pages" and kind == "keywords" and not any(_kwish(h) for h in nh)):
            raise IngestError(f"You chose top {kind}, but this file looks like top {auto}. We saw: " + ", ".join(seen) + f". Choose 'top {auto}' (or Auto) and try again.")
    mp = map_columns(heads, kind)
    for f in REQUIRED[kind]:
        if f not in mp:
            raise IngestError(f"Column for {f} not found — we saw: " + ", ".join(seen) + f". Rename your {LABEL[f]} column to '{'Keyword' if f == 'keyword' else 'URL'}' or export again with it included.")
    res = IngestResult(kind=kind, source_tool=detect_tool(heads), columns_seen=seen, header_line=hi + 1,
                       mapping={f: heads[i] for f, i in mp.items()})
    comp = clean_domain(competitor) if competitor else ""
    if comp and not HOST_OK.match(comp): raise IngestError(f"'{competitor}' does not look like a domain. Type it like example.com.")
    body = rows[hi + 1:]
    if not any(any(c for c in r) for r in body): raise IngestError("The file has column names but no data rows. Export the report again and make sure it has results.")
    if len(body) > MAX_ROWS:
        raise IngestError(f"This file has {len(body):,} rows; the limit is {MAX_ROWS:,}. Export the top {MAX_ROWS:,} rows instead.")
    from_name = "" if comp else domain_from_filename(filename)
    get = lambda r, f: (r[mp[f]] if f in mp and mp[f] < len(r) else "")
    cooked = []
    for off, r in enumerate(body):
        line = hi + 2 + off
        if not any(c for c in r): continue
        if re.match(r"^(total|grand total|totals|summary)\b", (r[0] if r else "").strip(), re.I): continue
        res.total_rows += 1
        if kind == "keywords" and not in_market(get(r, "country")): res.other_country += 1; continue
        try: row = (_page_row if kind == "pages" else _kw_row)(r, get, comp or from_name, res.source_tool, euro)
        except _Bad as b:
            res.rejected.append({"line": line, "reason": str(b), "value": (get(r, REQUIRED[kind][0]) or "")[:80]}); continue
        cooked.append((line, row))
    if res.other_country and not cooked and not res.rejected:
        raise IngestError(f"Every row in this file is for another country, not {MARKET[0]}. Export the report for {MARKET[0]} and upload that.")
    if not comp:
        hosts = Counter(clean_domain(urlsplit(row["url"]).netloc) for _, row in cooked if row.get("url"))
        if hosts:
            comp = hosts.most_common(1)[0][0]
            res.warnings.append(f"You did not enter a competitor domain, so we used '{comp}' from the page addresses in the file.")
            other = sum(n for h, n in hosts.items() if h != comp)
            if other: res.warnings.append(f"{other} rows have addresses on other websites; they were saved under '{comp}'. Upload them separately if that is wrong.")
        elif from_name:
            comp = from_name
            res.warnings.append(f"You did not enter a competitor domain, so we used '{comp}' from the file name.")
        elif kind == "keywords" or cooked:
            raise IngestError("Tell us which competitor this file is about (for example example.com). The file has no page addresses we can learn it from.")
    if res.other_country: res.warnings.append(f"{res.other_country} rows are for other countries. They were left out because this site works in {MARKET[0]}.")
    res.competitor = comp
    token = brand_token(comp)
    best = {}
    for line, row in cooked:
        row["competitor"] = row["competitor_domain"] = comp
        if kind == "keywords":
            if row["branded"] is None: row["branded"] = bool(token and token in re.sub(r"[^a-z0-9]", "", row["keyword"]))
            key = row["keyword"]
        else: key = url_key(row["url"])
        old = best.get(key)
        if old is None: best[key] = row; continue
        res.duplicates += 1
        if _better(kind, row, old): best[key] = row
    res.rows = list(best.values())
    for w in _warn_missing(kind, mp): res.warnings.append(w)
    if not res.rows and not res.rejected: res.warnings.append("The file has column names but no data rows.")
    return res


def _warn_missing(kind, mp):
    out = []
    if kind == "pages" and "traffic" not in mp: out.append("No traffic column found, so page traffic is left empty (DATA NOT AVAILABLE).")
    if kind == "keywords":
        if "volume" not in mp: out.append("No search volume column found, so volume is left empty (DATA NOT AVAILABLE).")
        if "position" not in mp: out.append("No position column found, so ranking position is left empty (DATA NOT AVAILABLE).")
    return out


def _better(kind, new, old):
    if kind == "keywords":
        a, b = new.get("position"), old.get("position")
        if a is not None and b is not None and a != b: return a < b
        if (a is None) != (b is None): return b is None
    return (new.get("traffic") or 0) > (old.get("traffic") or 0)


class _Bad(Exception): pass


def _num(r, get, f, label, lo=None, hi=None, ints=False, euro=False):
    v, err = parse_number(get(r, f), euro)
    if err: raise _Bad(f"{label}: {err}")
    if v is None: return None
    if lo is not None and v < lo: raise _Bad(f"{label} cannot be below {lo} (found {v})")
    if hi is not None and v > hi: raise _Bad(f"{label} cannot be above {hi} (found {v})")
    return int(round(v)) if ints else v


def _page_row(r, get, comp, tool, euro=False):
    url, err = normalise_url(get(r, "url"), comp)
    if err: raise _Bad(err)
    top = (get(r, "top_keyword") or "").strip() or None
    here = in_market(get(r, "country"))          # the page is kept, but a top phrase from another country is not demand here
    return {"url": url, "traffic": _num(r, get, "traffic", "Traffic", 0, euro=euro), "keywords_count": _num(r, get, "keywords_count", "Number of keywords", 0, None, True, euro=euro),
            "top_keyword": top if here else None, "top_kw_volume": _num(r, get, "top_kw_volume", "Top keyword volume", 0, None, True, euro=euro) if here else None,
            "top_kw_position": _num(r, get, "top_kw_position", "Top keyword position", 0, 1000, euro=euro) if here else None,
            "page_type": (get(r, "page_type") or "").strip() or None, "source_tool": tool}


def _kw_row(r, get, comp, tool, euro=False):
    k = norm_kw(get(r, "keyword"))
    if not k: raise _Bad("keyword is empty")
    if re.match(r"^[=@]|^[+-][=(@]", k): raise _Bad(f"'{k[:40]}' looks like a spreadsheet formula, not a keyword")
    if len(k) > 200: raise _Bad("keyword is longer than 200 characters")
    if not re.search(r"[^\W_]", k): raise _Bad(f"'{k[:40]}' is not a keyword")
    if re.match(r"^https?://", k): raise _Bad("keyword column contains a web address; check the column choice")
    url = None
    if get(r, "url").strip():
        url, err = normalise_url(get(r, "url"), comp)
        if err: url = None            # a bad address does not make the keyword unusable
    vol = _num(r, get, "volume", "Volume", 0, None, True, euro=euro)
    pos = _num(r, get, "position", "Position", 0, 1000, euro=euro)
    if pos is not None and pos < 1 and pos != 0: raise _Bad(f"Position must be 1 or higher (found {pos})")
    if pos == 0: pos = None            # Semrush/Ahrefs use 0 for "not ranking"
    locs = _num(r, get, "locations", "Locations", 0, euro=euro); traffic = _num(r, get, "traffic", "Traffic", 0, euro=euro)
    if (locs or 0) > 1: pos = None     # an average over several countries is not the position in ours
    if locs == 0: traffic = None       # lost phrase: ranks nowhere now, the traffic in the file is the old one
    kd = _num(r, get, "difficulty", "Difficulty", 0, 100, euro=euro)
    cpc = _num(r, get, "cpc", "CPC", 0, euro=euro)
    intents = infer_intent(k)
    txt = (get(r, "intent") or "").lower()
    if txt:
        intents = {"informational": "informational" in txt, "commercial": "commercial" in txt, "transactional": "transactional" in txt}
    for f in ("informational", "commercial", "transactional"):
        if get(r, f) != "": intents[f] = truthy(get(r, f))
    if not any(intents.values()): intents["informational"] = True    # a plain search phrase; keeps it visible to idea builder
    br = get(r, "branded")
    return {"keyword": k, "volume": vol, "difficulty": kd, "kd": kd, "cpc": cpc, "position": pos, "traffic": traffic,
            "url": url, "branded": truthy(br) if br != "" else None, "serp_features": (get(r, "serp_features") or "").strip() or None,
            **intents, "source_tool": tool}


# ---------------------------------------------------------------- saving
PAGE_COLS = ["url", "traffic", "keywords_count", "top_keyword", "top_kw_volume", "top_kw_position", "page_type", "competitor", "competitor_domain", "source_tool"]
KW_COLS = ["keyword", "volume", "difficulty", "kd", "cpc", "position", "traffic", "url", "branded", "informational", "commercial", "transactional",
           "serp_features", "competitor", "competitor_domain", "source_tool"]


def save_columns(result):
    """The columns this file really has. Two exports of one site often hold the same phrases with different columns; writing empty values
    for the missing ones would wipe the difficulty and page address that the other file brought (see keep_known)."""
    always = {"competitor", "competitor_domain", "source_tool", "keyword", "branded", "informational", "commercial", "transactional"} | ({"url"} if result.kind == "pages" else set())
    drop = {"position"} if "locations" in result.mapping else set()         # there it is an average over countries: never overwrite a real position with it
    return [c for c in (PAGE_COLS if result.kind == "pages" else KW_COLS) if c not in drop and (c in always or ("difficulty" if c == "kd" else c) in result.mapping)]


def keep_known(result, rows, stored):
    """Fills columns this file does not have from the rows already stored (`stored`), so a second export adds to the first instead of emptying it."""
    has = set(save_columns(result)); key = "url" if result.kind == "pages" else "keyword"
    old = {r.get(key): r for r in stored}
    return [{c: old[r[key]][c] if c not in has and (old.get(r[key]) or {}).get(c) is not None else v for c, v in r.items()} for r in rows]


def _stored(sb, table, site_id, competitor):
    out = []
    while True:
        part = sb.select(table, site_id=f"eq.{site_id}", competitor=f"eq.{competitor}", order="id.asc", limit="1000", offset=str(len(out)))
        out += part
        if len(part) < 1000: return out


def save(sb, site_id, filename, result=None, error=None, kind=None, competitor=None):
    """Writes the upload record and (when there are rows) the data. Never raises on bad data: a failure is stored with a plain reason.
    sb = seo_agent.sb (select/insert/upsert). Returns the competitor_uploads row."""
    if result is None or not result.rows:
        reason = str(error) if error else (result.reason if result else "Nothing was imported.")
        row = {"site_id": site_id, "kind": (result.kind if result and result.kind else kind or "pages"), "filename": filename[:200], "source_tool": result.source_tool if result else "generic",
               "rows_ok": 0, "rows_bad": result.rows_bad if result else 0, "status": "failed", "reason": reason[:1000],
               "competitor_domain": (result.competitor if result else (competitor or "")) or None,
               "details": {"rejected": result.rejected[:100] if result else [], "columns_seen": result.columns_seen if result else []}}
        return sb.insert("competitor_uploads", [row])[0]
    up = sb.insert("competitor_uploads", [{"site_id": site_id, "kind": result.kind, "filename": filename[:200], "source_tool": result.source_tool,
                                           "rows_ok": 0, "rows_bad": result.rows_bad, "status": "processing", "competitor_domain": result.competitor,
                                           "details": {"mapping": result.mapping, "warnings": result.warnings, "rejected": result.rejected[:100], "columns_seen": result.columns_seen}}])[0]
    table, on = ("competitor_pages", "site_id,competitor,url") if result.kind == "pages" else ("competitor_keywords", "site_id,competitor,keyword")
    cols = PAGE_COLS if result.kind == "pages" else KW_COLS
    try:
        rows = [{"site_id": site_id, "upload_id": up["id"], **{c: r.get(c) for c in cols}} for r in result.rows]
        sb.upsert(table, keep_known(result, rows, _stored(sb, table, site_id, result.competitor)), on)
    except Exception as e:
        try:
            from .failure_reasons import explain
            reason = explain(e)[1]
        except Exception: reason = "The data could not be saved just now. Try the upload again in a few minutes."
        sb.update("competitor_uploads", {"id": up["id"]}, {"status": "failed", "reason": reason[:1000]})
        up.update(status="failed", reason=reason); return up
    sb.update("competitor_uploads", {"id": up["id"]}, {"rows_ok": result.rows_ok, "status": result.status, "reason": result.reason[:1000] or None})
    up.update(rows_ok=result.rows_ok, status=result.status, reason=result.reason); return up


def ingest_file(sb, site_id, path, kind=None, competitor=None):
    """Convenience for scripts: read a file from disk, parse, save. Returns the upload row (never raises for bad files)."""
    import os
    name = os.path.basename(path)
    try:
        with open(path, "rb") as f: data = f.read()
        res = parse_file(data, name, kind, competitor)
    except IngestError as e: return save(sb, site_id, name, None, error=e, kind=kind, competitor=competitor)
    except OSError: return save(sb, site_id, name, None, error="We could not open that file.", kind=kind, competitor=competitor)
    return save(sb, site_id, name, res)
