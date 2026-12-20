// node tests/ts_parity.js <compiled ingest.js>   -> compares the TypeScript importer with the Python golden file (fixtures/ingest/expected.json)
const fs = require("fs"), path = require("path"), assert = require("assert");
const lib = require(path.resolve(process.argv[2]));
const FIX = path.join(__dirname, "fixtures", "ingest");
const COMP = { "gsc_queries.csv": "example-hospital.com", "moz_keyword_explorer.csv": "spine-example.com", "ubersuggest_keywords.xlsx": "shoulder-example.com", "generic_semicolon.csv": "vein-example.com" };
const exp = JSON.parse(fs.readFileSync(path.join(FIX, "expected.json"), "utf8"));
let bad = 0;
for (const name of Object.keys(exp)) {
  let got;
  try {
    const r = lib.parseFile(fs.readFileSync(path.join(FIX, name)), name, null, COMP[name] || null);
    got = { kind: r.kind, source_tool: r.source_tool, competitor: r.competitor, mapping: r.mapping, rows: r.rows, rejected: r.rejected.map(x => ({ line: x.line, reason: x.reason })),
      duplicates: r.duplicates, status: r.status, reason: r.reason, warnings: r.warnings };
  } catch (e) { if (!(e instanceof lib.IngestError)) throw e; got = { error: e.message }; }
  try { assert.deepStrictEqual(JSON.parse(JSON.stringify(got)), exp[name]); console.log("ok  ", name); }
  catch (e) { bad++; console.log("FAIL", name); console.log(String(e.message).split("\n").slice(0, 25).join("\n")); }
}
// number vectors
const nums = [["1,234", 1234], ["1.2K", 1200], ["3.4m", 3400000], ["1,2K", 1200], ["12%", 12], ["<10", 10], ["1.7k-2.9k", 1700], ["501-850", 501], ["$1,200.50", 1200.5], ["1.234.567", 1234567],
  ["1,234.56", 1234.56], ["1.234,56", 1234.56], ["2,5", 2.5], ["0", 0], ["n/a", null], ["-", null], ["", null], ["1 234", 1234]];
for (const [i, w] of nums) { const [v, e] = lib.parseNumber(i); if (v !== w || e) { bad++; console.log("FAIL number", i, v, e); } }
for (const i of ["abc", "12abc", "1.2.3x", "K"]) { const [v, e] = lib.parseNumber(i); if (v !== null || !e) { bad++; console.log("FAIL reject", i); } }
const [v1] = lib.parseNumber("2.400", true), [v2] = lib.parseNumber("2.400"); if (v1 !== 2400 || v2 !== 2.4) { bad++; console.log("FAIL euro"); }
for (const [raw, comp, want] of [["https://www.Example.com/A/?utm_source=x&id=2#frag", "", "https://www.example.com/A/?id=2"], ["example.com/page", "", "https://example.com/page"], ["//cdn.example.com/x", "", "https://cdn.example.com/x"], ["/blog/x", "example.com", "https://example.com/blog/x"], ["https://example.com", "", "https://example.com/"]]) {
  const [u] = lib.normaliseUrl(raw, comp); if (u !== want) { bad++; console.log("FAIL url", raw, u); } }
for (const raw of ["", "hello world", "ftp://example.com/x", "/only/path", "javascript:alert(1)", "justtext", "https://nodot/x"]) { if (lib.normaliseUrl(raw, "")[0] !== null) { bad++; console.log("FAIL url reject", raw); } }
// typo tolerant + single column + errors
const t = lib.parseFile(Buffer.from("Keywrd,Volum,Postion\nknee pain,100,3\n"), "x.csv", "keywords", "example.com"); if (t.rows[0].volume !== 100 || t.rows[0].position !== 3) { bad++; console.log("FAIL typo"); }
console.log(bad ? `\n${bad} PROBLEMS` : "\nTS and Python agree on every fixture"); process.exit(bad ? 1 : 0);
