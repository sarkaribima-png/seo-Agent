import os, requests
def _h(extra=None):
    k = os.environ["SUPABASE_SERVICE_KEY"]; h = {"apikey": k, "Authorization": f"Bearer {k}", "Content-Type": "application/json"}
    h.update(extra or {}); return h
def _check(r):
    """raise_for_status(), but keep what the database said (PostgREST sends {code, message}). Without it every failure reads '400 Client Error' and the
    plain-English explainer (failure_reasons.py: missing table, missing column, security rule) cannot tell them apart."""
    if r.ok: return r
    try: j = r.json(); why = f"{j.get('code', '')} {j.get('message', '')}".strip()
    except Exception: why = (r.text or "")[:200]
    raise requests.HTTPError(f"{r.status_code} {r.reason} for {r.request.method} {r.url.split('?')[0].rsplit('/rest/v1/', 1)[-1]}: {why}"[:400], response=r)
def _u(t): return os.environ["SUPABASE_URL"].rstrip("/") + "/rest/v1/" + t
def select(t, **params):
    r = requests.get(_u(t), headers=_h(), params=params, timeout=30); _check(r); return r.json()
def insert(t, rows):
    r = requests.post(_u(t), headers=_h({"Prefer": "return=representation"}), json=rows, timeout=60); _check(r); return r.json()
def upsert(t, rows, on, chunk=1000):
    for i in range(0, len(rows), chunk):
        r = requests.post(_u(t), headers=_h({"Prefer": "resolution=merge-duplicates"}), params={"on_conflict": on},
                          json=rows[i:i + chunk], timeout=120); _check(r)
def update(t, match, data):
    r = requests.patch(_u(t), headers=_h(), params={k: f"eq.{v}" for k, v in match.items()}, json=data, timeout=30); _check(r)
