"""Phase 2: write drafts for approved ideas, make images, create WordPress drafts, publish approved posts.
Run: python -m seo_agent.content make|write|publish|plan|agent <site_id|all>
  make     "Prepare my posts": plan, choose the best topics, write them. Never publishes: a person approves every post
  write    drafts for approved topics      publish  approved posts go live now (publisher.publish_now: the one publish path)      plan  build the topic plan (planner.generate)"""
import os, re, io, sys, json, time, base64, html as htmlmod, datetime as dt
import requests
from . import sb
from . import failure_reasons as FR
from . import draft_gates, plan_status, extras, plan_limits
from .humanize import RULES, lint, plain, count_words, spaceless

TARGET_GRADE = float(os.environ.get("READABILITY_TARGET", "5.5"))
MAX_DRAFTS = int(os.environ.get("MAX_DRAFTS_PER_RUN", "2"))
MAKE_MINUTES = 40             # no sign of life for longer than this: the "make" run died
MAX_TRIES = 2                 # automatic tries per topic; after that a person has to press Write / Retry
WRITING_MINUTES = 90          # a topic "being written" for longer than this belongs to a run that died
UPLOAD_TRIES = 3
MAKE_PAUSE = float(os.environ.get("MAKE_PAUSE", "2"))         # lets two runs started in the same second see each other
UPLOAD_WAIT = float(os.environ.get("UPLOAD_WAIT", "5"))      # seconds before the 2nd try; three times as long before the 3rd
MODEL = os.environ.get("CONTENT_MODEL", "claude-sonnet-5-5")
IMG_MODEL = os.environ.get("OPENAI_IMAGE_MODEL", "gpt-image-1")
IMG_STYLE = {"medical": "Photorealistic editorial photograph, natural window light, soft neutral and warm palette, shallow depth of field, "
                        "50mm lens, high detail, natural skin texture, calm mood. Adults only, always fully clothed in plain everyday clothes "
                        "(sports top, tank top, loose shirt). No text, no letters, no logos, no watermarks, no nudity, no bare breasts or genitals, "
                        "no scars, marks, bruises or surgical lines, no before-and-after, no surgery, no medical procedures, no syringes. Scene: ",
             "default": "Photorealistic editorial photograph, natural light, soft palette, shallow depth of field, high detail. "
                        "No text, no letters, no logos, no watermarks. Scene: "}
BANNER_NOTE = " Composition: main subject on the right side of the frame; keep the left 45 percent calm, soft and uncluttered for a headline."
FEATURED_MODE = os.environ.get("FEATURED_MODE", "none")   # none: you add the featured image yourself | banner: agent makes a title banner
IMAGE_COUNT = int(os.environ.get("IMAGE_COUNT", "2"))      # photos placed inside the post
TEMPLATE_MARKER = os.environ.get("TEMPLATE_MARKER", "kb-content")
CAPTION = os.environ.get("IMAGE_CAPTION", "Illustrative image")
CAPTION_HTML = f"<figcaption>{CAPTION}</figcaption>" if CAPTION else ""
FONT_URL = "https://raw.githubusercontent.com/google/fonts/main/ofl/poppins/Poppins-Bold.ttf"

SYS = """You write blog posts for a website. The reader is a normal adult who is not an expert. Write like a careful, kind human.
READABILITY: aim for US school grade 5 or lower. Short sentences (average under 12 words). Common words. When a medical or technical
term is needed, say it once and explain it in plain words in the same sentence. Active voice. One idea per sentence.
RHYTHM: mostly short sentences, but mix lengths on purpose. Add a few sentences of 14 to 20 words and a few of 3 to 6 words. Use contractions (it's, don't, you'll) now and then. Use small everyday examples. Do not make every sentence the same shape.
STRUCTURE: the first two sentences answer the main question of the post. Then 4 to 7 sections, each with an h2 heading (h3 allowed).
Use the primary keyword in the first 100 words and in one h2. Use secondary keywords where they fit naturally. No stuffing.
End with a short FAQ section (h2 'Frequently asked questions' with h3 class="kb-no-toc" questions and short answers) and then a short, calm line about
what to do next (for health topics: talk to a qualified doctor who can examine you). No summary closer.
FACTS: use only the facts supplied in 'brain' or very general, well known knowledge stated carefully. Never invent numbers, prices,
percentages, timelines, studies, awards, rankings or patient stories. For cost topics explain what changes the price, not a price.
Never promise results. Say once, plainly, that results and risks differ from person to person and a doctor must assess each case.
Never name competitors. Mention the clinic or doctor at most once and only with facts from 'brain'.
The post is ORIGINAL. You only know the topic and keywords, never copy anyone's wording.
PAGE TEMPLATE: the website page already shows the title, a table of contents, a consultation form, a call-to-action, the author box and related
posts. Do NOT write any call-to-action, 'book now', 'call us', contact details, author bio, table of contents or links to other posts.
FORMAT: HTML only inside <article>: h2, h3, p, ul, ol, li, and when useful ONE table and ONE blockquote. Table: a header row, 2 to 4 columns,
only to compare options or factors in plain words, no numbers unless they are in 'brain'. Blockquote: one key point or safety note, 1 to 2 sentences.
The FAQ questions must be written as <h3 class="kb-no-toc">. No h1, no bold, no inline styles, no emojis.
""" + RULES + """
OUTPUT, exactly these tags and nothing else:
<meta_title>30-60 characters, contains the primary keyword</meta_title>
<meta_description>110-155 characters, plain, gives a reason to click, no claims</meta_description>
<slug>short-lowercase-slug</slug>
<image_prompts>["scene 1: wide calm lifestyle photo related to the topic","scene 2","scene 3"]</image_prompts>
IMAGE SCENES (photo ideas, decided by the topic): scene 1 goes near the top of the post. If the topic is about a body area or a cosmetic procedure, scene 1 is a clothed close-up of that area (for example torso in a plain sports top, waist and hips in plain leggings, side profile of the face), calm, no examination, no scars. Otherwise scene 1 is a calm lifestyle photo. The other scenes are ordinary life (a person resting at home, a bright kitchen, a doctor and patient talking at a desk). Never before-and-after, never an operation.
<article>...</article>"""


def tag(t, name):
    m = re.search(rf"<{name}>(.*?)</{name}>", t, re.S | re.I); return m.group(1).strip() if m else ""


def syllables(w):
    w = re.sub(r"[^a-z]", "", w.lower())
    if not w: return 0
    if len(w) <= 3: return 1
    w = re.sub(r"(?:[^laeiouy]es|ed|[^laeiouy]e)$", "", w); w = re.sub(r"^y", "", w)
    return max(1, len(re.findall(r"[aeiouy]{1,2}", w)))


def grade(html):
    """Flesch-Kincaid grade level (no extra libraries). Headings and list items count as sentences."""
    text = re.sub(r"</(h2|h3|p|li)>", ".\n", html or "", flags=re.I)
    t = plain(text)
    words = re.findall(r"[A-Za-z][A-Za-z'-]*", t)
    sents = [x for x in re.split(r"[.!?]+\s", t + " ") if re.search(r"[A-Za-z]", x)]
    if not words or not sents: return 99.0
    syl = sum(syllables(w) for w in words)
    return round(0.39 * len(words) / len(sents) + 11.8 * syl / len(words) - 15.59, 1)


def slugify(s): return re.sub(r"-+", "-", re.sub(r"[^a-z0-9]+", "-", s.lower())).strip("-")[:70]


def brain_context(site_id, profile):
    items = sb.select("brain_items", site_id=f"eq.{site_id}", status="eq.active", select="kind,title,body", order="created_at.desc", limit="80")
    rules = [r for r in sb.select("seo_rules", status="eq.active", select="title,rule,applies_to") if r["applies_to"] in ("all", profile)]
    parts, n = [], 0
    for i in items:
        if i["kind"] not in ("fact", "reference", "voice", "faq", "content"): continue
        s = f"[{i['kind']}] {i['title']}: {(i.get('body') or '')[:900]}"
        if n + len(s) > 8000: break
        parts.append(s); n += len(s)
    return {"facts_and_references": parts, "seo_rules": [f"{r['title']}: {r['rule']}" for r in rules][:20]}


_WRITING = {"site": None}      # the site whose post is being written now: for the cost list only
def claude(system, user, max_tokens=12000):
    """The only place in this file that calls the writing model."""
    import anthropic
    r = anthropic.Anthropic().messages.create(model=MODEL, max_tokens=max_tokens, system=system, messages=[{"role": "user", "content": user}])
    try:
        from . import llm
        u = r.usage; sb.insert("llm_usage", [{"agent": "writer", "site_id": _WRITING["site"], "model": MODEL, "input_tokens": u.input_tokens, "output_tokens": u.output_tokens, "cost_usd": llm._cost(MODEL, u.input_tokens, u.output_tokens), "stop_reason": getattr(r, "stop_reason", None)}])
    except Exception as e: print("llm usage not logged:", str(e)[:100])
    return "".join(b.text for b in r.content if getattr(b, "type", "") == "text")
def ask(user, prev="", max_tokens=12000): return claude(SYS, user, max_tokens)
LONG = 20000      # most other languages need far more tokens than English for the same text


HUM = """You are a careful human editor. Rewrite the article so it reads like a real person wrote it, not a machine. Keep every fact,
every heading and the same HTML tags (h2, h3, p, ul, li only). Do not add facts, numbers or claims. Keep the meaning and the length
(within 10 percent). Keep the language simple: short common words, reading grade about 5 to 6.
Make the rhythm uneven the way real writing is: some very short sentences, some longer ones of 15 to 22 words. Start sentences in
different ways. Use contractions now and then. Replace stiff phrases with plain ones. Cut filler and any sentence that only repeats the
point. Remove lists of exactly three that look forced. """ + RULES + """
Reply with the article HTML only inside <article></article>."""


def humanize_pass(art, banned, medical, target):
    new = tag(claude(HUM, art), "article")
    if not new: return art, False
    w0, w1 = count_words(plain(art)), count_words(plain(new))
    if grade(new) > max(TARGET_GRADE, grade(art)) or lint(new, banned, medical) or not (0.85 * w0 <= w1 <= 1.15 * w0): return art, False
    return new, True


def draft_article(site, idea, brain):
    banned = site.get("banned_terms") or []; medical = site.get("profile") == "medical"
    target = int(idea.get("word_count") or 1200)
    base = {"site": {"niche": site.get("niche"), "profile": site.get("profile"), "brand_voice": site.get("brand_voice"), "banned_terms": banned},
            "brain": brain, "post": {"title_idea": idea["title"], "primary_keyword": idea["primary_keyword"],
            "secondary_keywords": idea.get("secondary_keywords"), "post_type": idea.get("post_type"), "search_intent": idea.get("intent"),
            "target_words": target}, **extras.brief(idea)}
    foreign = extras.language(idea)      # the reading level and the "sounds machine-made" rules are for English
    best, feedback, prev = None, "", ""
    for attempt in range(3):
        user = json.dumps(base, ensure_ascii=False) if not prev else json.dumps({**base, "task": "REVISE the article below. Keep the facts and headings. Fix every problem listed.",
                                                           "problems": feedback, "previous_article": prev}, ensure_ascii=False)
        t = ask(user, max_tokens=LONG) if foreign else ask(user); art = tag(t, "article")
        if not art: feedback = "You must return the <article> tag with HTML."; continue
        g, words, issues = 0 if foreign else grade(art), count_words(plain(art)), lint(art, banned, medical, foreign=True) if foreign else lint(art, banned, medical)
        bad = []
        if g > TARGET_GRADE: bad.append(f"reading grade is {g}, must be {TARGET_GRADE} or lower: split long sentences (under 11 words on average), use simpler words")
        if words < target * 0.85: bad.append(f"too short: {words} words, need about {target}" + (" (without spaces: 2 Chinese or Japanese characters, or 5 Thai, Lao, Khmer or Burmese ones, count as one word)" if spaceless(plain(art)) else ""))
        if words > target * 1.2: bad.append(f"too long: {words} words, need about {target}")
        bad += issues
        score = max(0, g - TARGET_GRADE) * 2 + len(issues) * 3 + (5 if words < target * 0.85 or words > target * 1.2 else 0)
        if best is None or score < best["score"]:
            best = {"score": score, "t": t, "art": art, "grade": g, "words": words, "issues": issues}
        if not bad: break
        feedback, prev = "; ".join(bad), art
    if not best: raise RuntimeError("Claude returned no article")
    if foreign: return best
    try:
        new, ok = humanize_pass(best["art"], banned, medical, target)
        if ok: best.update(art=new, grade=grade(new), words=count_words(plain(new)), issues=lint(new, banned, medical))
        print("humanizer pass:", "applied" if ok else "skipped (rewrite broke a rule)")
    except Exception as e:
        print("humanizer pass failed:", str(e)[:150])
    return best


PREFER = ["gpt-image-2", "gpt-image-1.5", "gpt-image-1", "gpt-image-1-mini", "chatgpt-image-latest", "dall-e-3"]


def pick_image_model(key):
    if os.environ.get("OPENAI_IMAGE_MODEL"): return os.environ["OPENAI_IMAGE_MODEL"], ""
    try:
        r = requests.get("https://api.openai.com/v1/models", headers={"Authorization": f"Bearer {key}"}, timeout=30); r.raise_for_status()
        ids = [m["id"] for m in r.json()["data"]]
    except Exception as e:
        return None, f"could not list OpenAI models: {str(e)[:120]}"
    for p in PREFER:
        if p in ids: return p, ""
    cand = sorted(i for i in ids if "image" in i or i.startswith("dall-e"))
    return (cand[0], "") if cand else (None, "no image model on this OpenAI key; models seen: " + ", ".join(sorted(ids)[:12]))


def make_images(prompts, profile):
    key = os.environ.get("OPENAI_API_KEY")
    if not key: return [], "OPENAI_API_KEY missing"
    model, why = pick_image_model(key)
    if not model: return [], why
    print("image model:", model)
    style = IMG_STYLE["medical"] if profile == "medical" else IMG_STYLE["default"]; out, note = [], ""
    banner = FEATURED_MODE == "banner"
    for idx, p in enumerate(prompts[:(3 if banner else IMAGE_COUNT)]):
        prompt = style + str(p)[:600] + (BANNER_NOTE if (banner and idx == 0) else ""); last = ""
        quality = os.environ.get("OPENAI_IMAGE_QUALITY_BANNER", "high") if (banner and idx == 0) else os.environ.get("OPENAI_IMAGE_QUALITY", "medium" if banner else "high")
        for body in ({"model": model, "prompt": prompt, "size": "1536x1024", "n": 1}, {"model": model, "prompt": prompt}):
            try:
                if body.get("size") and model.startswith("gpt-image"): body["quality"] = quality
                r = requests.post("https://api.openai.com/v1/images/generations", headers={"Authorization": f"Bearer {key}"}, json=body, timeout=240)
                if not r.ok: last = f"{model}: {r.status_code} {r.text[:300]}"; continue
                d = r.json()["data"][0]
                raw = base64.b64decode(d["b64_json"]) if d.get("b64_json") else requests.get(d["url"], timeout=60).content
                out.append((raw, str(p))); last = ""; break
            except Exception as e:
                last = f"{model}: {str(e)[:300]}"
        if last and ("moderation" in last.lower() or "safety" in last.lower()):
            try:
                body = {"model": model, "prompt": style + "A calm adult in everyday clothes resting in a bright room at home, face turned slightly away." + (BANNER_NOTE if (banner and idx == 0) else "")}
                r = requests.post("https://api.openai.com/v1/images/generations", headers={"Authorization": f"Bearer {key}"}, json=body, timeout=240)
                if r.ok:
                    d = r.json()["data"][0]; raw = base64.b64decode(d["b64_json"]) if d.get("b64_json") else requests.get(d["url"], timeout=60).content
                    out.append((raw, "calm lifestyle photo")); last = ""
            except Exception as e:
                last = f"{model}: {str(e)[:200]}"
        if last: note = "image failed: " + last
    return out, note


def to_webp(raw):
    try:
        from PIL import Image
        im = Image.open(io.BytesIO(raw)).convert("RGB"); b = io.BytesIO(); im.save(b, "WEBP", quality=82)
        return b.getvalue(), "image/webp", "webp", im.size
    except Exception:
        return raw, "image/png", "png", (1536, 1024)


def get_font(size):
    from PIL import ImageFont
    path = "/tmp/Poppins-Bold.ttf"
    try:
        if not os.path.exists(path):
            r = requests.get(FONT_URL, timeout=30); r.raise_for_status(); open(path, "wb").write(r.content)
        return ImageFont.truetype(path, size)
    except Exception:
        for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"):
            if os.path.exists(p): return ImageFont.truetype(p, size)
        return ImageFont.load_default()


def fetch_logo(site_id):
    try:
        rows = sb.select("brain_items", site_id=f"eq.{site_id}", kind="eq.logo", status="eq.active", select="file_path", order="created_at.desc", limit="1")
        if not rows or not rows[0].get("file_path"): return None
        k = os.environ["SUPABASE_SERVICE_KEY"]
        r = requests.get(os.environ["SUPABASE_URL"].rstrip("/") + "/storage/v1/object/brain/" + rows[0]["file_path"],
                         headers={"apikey": k, "Authorization": f"Bearer {k}"}, timeout=30)
        return r.content if r.ok else None
    except Exception:
        return None


def compose_banner(raw, title, color, logo):
    """Our own banner: generated photo + soft light panel + headline (words before ':' in the brand colour) + logo."""
    from PIL import Image, ImageDraw
    im = Image.open(io.BytesIO(raw)).convert("RGB"); W, H = im.size
    fade = Image.new("L", (W, H), 0); px = fade.load(); edge = int(W * 0.62)
    for x in range(edge):
        a = int(235 * (1 - x / edge) ** 0.9)
        for y in range(H): px[x, y] = a
    im.paste(Image.new("RGB", (W, H), (255, 255, 255)), (0, 0), fade)
    d = ImageDraw.Draw(im); head, _, rest = title.partition(":"); hw = head.split(); words = ([(w, True) for w in hw[:-1]] + [(hw[-1] + ":", True)] if hw and rest else [(w, True) for w in hw]) + [(w, False) for w in rest.split()]
    if not rest: words = [(w, i < 3) for i, w in enumerate(head.split())]
    size = int(H * 0.072); maxw = int(W * 0.5); x0, y0 = int(W * 0.06), int(H * 0.16)
    while True:
        font = get_font(size); lines, cur, curw = [], [], 0
        for w, acc in words:
            ww = d.textlength(w + " ", font=font)
            if cur and curw + ww > maxw: lines.append(cur); cur, curw = [], 0
            cur.append((w, acc)); curw += ww
        lines.append(cur)
        if len(lines) * size * 1.25 < H * 0.62 or size < 26: break
        size -= 4
    y = y0
    for ln in lines:
        x = x0
        for w, acc in ln:
            d.text((x, y), w, font=font, fill=color if acc else "#0f1b33"); x += d.textlength(w + " ", font=font)
        y += int(size * 1.25)
    d.rectangle([x0, y + int(size * 0.2), x0 + int(W * 0.09), y + int(size * 0.2) + 6], fill=color)
    if CAPTION:
        f2 = get_font(max(14, int(H * 0.026))); tw = d.textlength(CAPTION, font=f2); px_, py_ = W - tw - int(W * 0.02), H - int(H * 0.055)
        d.text((px_ + 1, py_ + 1), CAPTION, font=f2, fill=(0, 0, 0)); d.text((px_, py_), CAPTION, font=f2, fill=(255, 255, 255))
    if logo:
        try:
            lg = Image.open(io.BytesIO(logo)).convert("RGBA"); h = int(H * 0.09); lg = lg.resize((int(lg.width * h / lg.height), h))
            im.paste(lg, (x0, H - h - int(H * 0.06)), lg)
        except Exception: pass
    b = io.BytesIO(); im.save(b, "PNG"); return b.getvalue()


def upload_media(w, raw, name, alt):
    """Upload one picture. A slow or broken connection gets up to 3 tries with a pause in between and a new connection each time; a refused login is not repeated."""
    for n in range(1, UPLOAD_TRIES + 1):
        try: return _upload_media(w, raw, name, alt)
        except Exception as e:
            st = getattr(getattr(e, "response", None), "status_code", None)
            final = n == UPLOAD_TRIES or st in (400, 401, 403, 413, 415) or FR.explain_full(e)["code"] in ("FTP_LOGIN_FAILED", "FTP_SECRET_MISSING")
            print(f"picture upload, try {n} failed:", FR.redact(e, 150))
            if hasattr(w, "reset"): w.reset()
            if final: raise
            time.sleep(UPLOAD_WAIT * 3 ** (n - 1))


def _upload_media(w, raw, name, alt):
    data, ctype, ext, size = to_webp(raw)
    if getattr(w, "static", False):
        return {"id": name, "url": w.upload_image(data, f"{name}.{ext}"), "alt": alt, "w": size[0], "h": size[1]}
    r = requests.post(w.base + "/wp-json/wp/v2/media", auth=w.auth, timeout=180, data=data,
                      headers={"Content-Disposition": f'attachment; filename="{name}.{ext}"', "Content-Type": ctype})
    r.raise_for_status(); m = r.json()
    requests.post(f"{w.base}/wp-json/wp/v2/media/{m['id']}", auth=w.auth, timeout=60, json={"alt_text": alt, "title": alt[:80]})
    return {"id": m["id"], "url": m["source_url"], "alt": alt, "w": size[0], "h": size[1]}


def place_images(art, imgs):
    """Put image 1 after the intro, the others after the first paragraph of the 3rd and 5th section."""
    if not imgs: return art
    fig = lambda i: (f'<figure class="wp-block-image size-large"><img src="{i["url"]}" alt="{htmlmod.escape(i["alt"], True)}" '
                     f'width="{i.get("w", 1536)}" height="{i.get("h", 1024)}" loading="lazy" />{CAPTION_HTML}</figure>')
    parts = re.split(r"(?i)(?=<h2[ >])", art); spots = {(0 if parts[0].strip() else 1): 0, 3: 1, 5: 2}; out = []
    for n, part in enumerate(parts):
        k = spots.get(n)
        if k is not None and k < len(imgs):
            m = re.search(r"</p>", part, re.I)
            if m: part = part[:m.end()] + fig(imgs[k]) + part[m.end():]
        out.append(part)
    return "".join(out)


def pick_category(w, site):
    """Use sites.post_category if set, otherwise the category most of the latest posts already use."""
    try:
        want = (site.get("post_category") or "").strip().lower()
        if want:
            for c in requests.get(w.base + "/wp-json/wp/v2/categories", auth=w.auth, timeout=30, params={"search": want, "per_page": 20, "_fields": "id,slug,name"}).json():
                if want in (c["slug"].lower(), c["name"].lower()): return c["id"]
        from collections import Counter
        posts = requests.get(w.base + "/wp-json/wp/v2/posts", auth=w.auth, timeout=30, params={"per_page": 40, "status": "publish", "_fields": "categories"}).json()
        cnt = Counter(c for p in posts for c in p.get("categories", []) if c != 1)
        return cnt.most_common(1)[0][0] if cnt else None
    except Exception:
        return None


FIXMETA = """You write the title and the description that Google shows for a page. Plain English, true to the article, no claims, no promises, no numbers that
are not in the article, no clinic or doctor names. Fix the problems you are given. Count the characters.
Reply with exactly these tags and nothing else:
<meta_title>40-58 characters, contains the primary keyword, a complete phrase</meta_title>
<meta_description>120-150 characters, one or two complete sentences</meta_description>"""


def fit_meta(site, idea, art, mt, md):
    """Title and description inside the limits: cut at a word if too long; if that is not enough, ask the model once. What still does not fit is left for the gate to report."""
    G = draft_gates; T = lambda x: G.fit_text(x, G.TITLE_MIN, G.TITLE_MAX); D = lambda x: G.fit_text(x, G.META_MIN, G.META_MAX)
    mt, md = T(mt), D(md)
    if G.title_ok(site, mt) and G.meta_ok(site, md): return mt, md
    why = []; wide = " (each Chinese, Japanese or Korean character counts as 2)" if G.width(mt + md) > len(mt + md) else ""
    if not G.title_ok(site, mt): why.append(f"title: has {G.width(mt)} characters{wide}, must have {G.TITLE_MIN} to {G.TITLE_MAX}" + "".join(f"; may not say '{c}'" for c in G.claim_problems(site, mt)))
    if not G.meta_ok(site, md): why.append(f"description: has {G.width(md)} characters{wide}, must have {G.META_MIN} to {G.META_MAX}" + "".join(f"; may not say '{c}'" for c in G.claim_problems(site, md)))
    try:
        t = claude(FIXMETA, json.dumps({"problems": why, "title": mt, "description": md, **({"write_in_language": extras.language(idea)} if extras.language(idea) else {}), "topic": idea["title"], "primary_keyword": idea["primary_keyword"], "article": plain(art)[:3000]}, ensure_ascii=False), 1500 if extras.language(idea) else 600)
        a, b = T(tag(t, "meta_title")), D(tag(t, "meta_description"))
        if not G.title_ok(site, mt) and G.title_ok(site, a): mt = a
        if not G.meta_ok(site, md) and G.meta_ok(site, b): md = b
    except Exception as e: print("title/description fix failed:", FR.redact(e, 150))
    return mt, md


def draft_problems(site, row):
    """Plain reasons why this draft could not go live: the draft gates plus the publisher's own text gates, so nothing the owner approves bounces back later."""
    from . import publisher
    res = draft_gates.check_post(site, row); out = list(res["reasons"])
    for k, v in publisher.text_gates(site, row, sys.modules[__name__]).items():
        if not v["ok"] and not (k == "word_count" and not res["gates"]["word_count"]["ok"]) and not (k == "claims" and not (res["gates"]["claims"]["ok"] and res["gates"]["competitors"]["ok"])):
            out.append(draft_gates.plain_gate(k, v["detail"]))
    if extras.language(row): out += extras.foreign_problems(site, row)
    return out


def repair(site, idea, brain, art, mt, md, reasons):
    """ONE more round with the model: fix exactly these reasons. -> (article, title, description), or None when there is nothing usable."""
    tgt = int(idea.get("word_count") or 1200)
    ask_for = {"task": "REPAIR the article below. Fix EXACTLY the problems listed and change nothing else. Keep the headings, the facts and the HTML tags. Do not add facts or numbers. "
                       "To fix a link, remove the <a> tag and keep its words. Return all output tags.",
               "problems": reasons, "target_words": tgt, "banned_terms": site.get("banned_terms") or [], "max_reading_grade": TARGET_GRADE, **({"write_in_language": extras.language(idea)} if extras.language(idea) else {}),
               "post": {"title": idea["title"], "primary_keyword": idea["primary_keyword"]}, "meta_title": mt, "meta_description": md, "brain": brain, "previous_article": art}
    if any("link(s) to your own pages" in r for r in reasons): ask_for["pages_you_may_link_to"] = draft_gates.load_known_urls(site["id"])[:40]
    t = json.dumps(ask_for, ensure_ascii=False); t = ask(t, max_tokens=LONG) if extras.language(idea) else ask(t); new = tag(t, "article")
    if not new: return None
    nums = lambda x: set(re.findall(r"\d+(?:[.,]\d+)*", x)); extra = nums(plain(new)) - nums(plain(art)) - nums(json.dumps([brain, idea["title"], idea["primary_keyword"]], default=str))
    if extra: print("repair not used: it added numbers that are not in our facts:", sorted(extra)[:5]); return None
    G = draft_gates; a, b = G.fit_text(tag(t, "meta_title"), G.TITLE_MIN, G.TITLE_MAX), G.fit_text(tag(t, "meta_description"), G.META_MIN, G.META_MAX)
    return new, (a if not G.title_ok(site, mt) and G.title_ok(site, a) else mt), (b if not G.meta_ok(site, md) and G.meta_ok(site, b) else md)


def write_one(site, idea, w):
    _WRITING["site"] = site["id"]
    brain = brain_context(site["id"], site.get("profile")); static = getattr(w, "static", False)
    best = draft_article(site, idea, brain); t = best["t"]
    try: prompts = json.loads(tag(t, "image_prompts") or "[]")
    except ValueError: prompts = []
    if not prompts: prompts = [idea["primary_keyword"] + " concept", idea["title"] + " concept"]
    raw, note = make_images(prompts, site.get("profile")); slug = slugify(tag(t, "slug") or idea["primary_keyword"]) or f"post-{idea['id']}"; imgs = []
    title = idea["title"]; logo = fetch_logo(site["id"]); color = site.get("brand_color") or "#2563eb"; pic_note = note
    for n, (b, p) in enumerate(raw):
        try:
            if n == 0 and FEATURED_MODE == "banner":
                try: b = compose_banner(b, title, color, logo)
                except Exception as e: note = f"banner text failed: {str(e)[:120]}"
            imgs.append(upload_media(w, b, f"{slug}-{n + 1}", (title if n == 0 else f"{idea['primary_keyword']}: {p}")[:120]))
        except Exception as e: pic_note = f"upload failed: {str(e)[:150]}"
    no_pictures = not imgs and bool(pic_note)      # pictures were wanted, and not one arrived
    if no_pictures: note = "The post was written without pictures."
    elif pic_note: note = "Not every picture could be added to this post."
    body = lambda art: place_images(art, imgs[1:] if FEATURED_MODE == "banner" else imgs)
    mt, md = fit_meta(site, idea, best["art"], tag(t, "meta_title") or title, tag(t, "meta_description"))
    if extras.language(idea):      # the topic is often typed in English: the headline comes from the writer
        head = plain(tag(t, "title")).strip()[:150]; title = head if len(head) > 2 and not draft_gates.claim_problems(site, head) else mt or title
    if draft_gates.claim_problems(site, title) and draft_gates.title_ok(site, mt): title = mt      # a topic name with a claim word can never go live; the checked page title can
    row = {"site_id": site["id"], "idea_id": idea["id"], "title": title, "slug": slug, "html": body(best["art"]), "meta_title": mt, "meta_description": md, "target_words": idea.get("word_count"), "images": imgs}
    if extras.language(idea): row["language"] = extras.language(idea)
    try:
        reasons = draft_problems(site, row)
        if reasons:
            print("draft needs a repair round:", reasons); fixed = None
            try: fixed = repair(site, idea, brain, best["art"], mt, md, reasons)
            except Exception as e: print("repair round failed:", FR.redact(e, 150))
            if fixed:
                new = {**row, "html": body(fixed[0]), "meta_title": fixed[1], "meta_description": fixed[2]}; left = draft_problems(site, new)
                print("after repair:", left or "all checks passed")
                if len(left) < len(reasons): row, reasons = new, left      # keep the better version
    except Exception as e: reasons = ["The quality check could not run (" + str(e)[:80] + "), so a person must look at this draft."]      # fail closed
    row.update(words=count_words(plain(row["html"])), grade=None if row.get("language") else grade(row["html"]), wp_post_id=None, status="needs_changes" if reasons else "draft")
    if not static:   # a plain HTML site gets its page file when the post is published; WordPress gets a draft now
        cat = pick_category(w, site)
        r = requests.post(w.base + "/wp-json/wp/v2/posts", auth=w.auth, timeout=90,
                          json={"title": title, "content": row["html"], "status": "draft", "slug": slug, "excerpt": row["meta_description"],
                                **({"featured_media": imgs[0]["id"]} if (imgs and FEATURED_MODE == "banner") else {}), **({"categories": [cat]} if cat else {})})
        r.raise_for_status(); row["wp_post_id"] = r.json()["id"]
        try: w.set_seo(row["wp_post_id"], row["meta_title"], row["meta_description"])
        except Exception as e: note = (note + " | " if note else "") + f"seo meta failed: {str(e)[:120]}"
        if FEATURED_MODE != "banner": note = (note + " | " if note else "") + "Add the featured image in WordPress before approving"
    row["issues"] = ([f"Written in {row['language']}: the reading level was not measured, please read it with extra care"] + lint(row["html"], site.get("banned_terms") or [], site.get("profile") == "medical", foreign=True) if row.get("language") else lint(row["html"], site.get("banned_terms") or [], site.get("profile") == "medical")) + ([note] if note else []) + ([draft_gates.needs_changes_note({"reasons": reasons})] if reasons else [])
    row["publish_on"] = proposed_day(site, idea)
    try: saved = sb.insert("content_posts", [row])
    except Exception as e:
        if "publish_on" not in str(e): raise
        row.pop("publish_on"); saved = sb.insert("content_posts", [row])      # database without the new column yet
    pid = (saved[0] if saved else {}).get("id") or f"idea-{idea['id']}"
    if no_pictures: FR.fail(site["id"], f"pictures:post:{pid}", "The post was written without pictures. " + pic_note, {"title": title})
    if reasons: FR.fail(site["id"], f"draft:post:{pid}", "draft needs changes: " + " ".join(reasons), {"title": title})
    return row


def proposed_day(site, idea):
    """Day suggested to the owner for this draft: the day of its plan item, or the next free day when that is over or full. None = no plan item (as soon as possible)."""
    from . import publisher as P
    try:
        r = sb.select("content_plan", idea_id=f"eq.{idea['id']}")
        if not r or not r[0].get("publish_date"): return None
        return str(P.next_free_day(site["id"], dt.date.fromisoformat(str(r[0]["publish_date"])[:10]), P.now_utc(), site, idea["id"]))
    except Exception as e: print("no date suggested:", str(e)[:150]); return None


def topic_post(idea_id):
    """The post already written for this topic, if any (rejected ones do not count: "Rewrite" rejects the old draft)."""
    return next((p for p in sb.select("content_posts", idea_id=f"eq.{idea_id}", select="id,status") if p.get("status") != "rejected"), None)


def stop_or_retry(site_id, idea, tries, error, text):
    """A topic was not finished: back in line for the next run, or, after the last automatic try, stopped with a card that says why."""
    sb.update("content_ideas", {"id": idea["id"]}, {"status": "approved", "error": str(error)[:300]}); ctx = {"title": idea.get("title")}
    if tries >= MAX_TRIES:
        plan_status.mark_idea(idea["id"], "failed", plan_status.plain_reason(error)); FR.fail(site_id, f"content:topic:{idea['id']}", f"topic stopped after {tries} tries: {FR.redact(error, 300)}", ctx)
    else: plan_status.mark_idea(idea["id"], "approved", force=True); (FR.waiting if text else FR.fail)(site_id, f"content:topic:{idea['id']}", text or error, ctx)


def recover_topics(site_id, now=None):
    """Topics left in 'drafting' by a run that was cut off would never be picked up again. Never raises."""
    now = now or dt.datetime.now(dt.timezone.utc); n = 0
    try:
        for i in sb.select("content_ideas", site_id=f"eq.{site_id}", status="eq.drafting"):
            at = plan_status.claim_time(i) or i.get("decided_at"); at = dt.datetime.fromisoformat(str(at).replace("Z", "+00:00")) if at else None
            if at and not at.tzinfo: at = at.replace(tzinfo=dt.timezone.utc)
            if at and now - at < dt.timedelta(minutes=WRITING_MINUTES): continue      # probably still being written
            n += 1
            if topic_post(i["id"]): sb.update("content_ideas", {"id": i["id"]}, {"status": "drafted", "error": None}); plan_status.mark_idea(i["id"], "in_review", force=True); continue
            stop_or_retry(site_id, i, i.get("attempts") or 0, "the writing run was cut off", "writing was interrupted")
        last = FR.latest(site_id, "content_make")
        if last and last.get("reason_code") == "PREPARING" and now - dt.datetime.fromisoformat(str(last["created_at"]).replace("Z", "+00:00")) > dt.timedelta(minutes=MAKE_MINUTES):
            FR.fail(site_id, "content_make", "preparing the posts was cut off")
    except Exception as e: print("could not check for interrupted topics:", str(e)[:150])
    return n


def write(site_id, limit=None, progress=None):
    """Write drafts for approved topics (at most `limit`). Also finishes the topics a "make" run left behind."""
    from . import run, wp
    cfg = run.sites()[site_id]; site = run.ensure_site(cfg)
    if site["mode"] == "paused": return FR.skipped(site_id, "content", "site paused")
    w = wp.client(cfg); recover_topics(site_id); FR.close_finished(site_id)
    ideas = sb.select("content_ideas", site_id=f"eq.{site_id}", status="eq.approved", order="decided_at.asc")      # attempts may be empty in old rows: count them here, not in the query
    line = [i for i in ideas if (i.get("attempts") or 0) < MAX_TRIES]; stopped = [i for i in ideas if i not in line]
    person = os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"      # Write / Retry was pressed: stopped topics get another try
    todo = (line + (stopped if person and limit is None else []))[:MAX_DRAFTS if limit is None else limit]
    for i in stopped:
        if i not in todo: FR.fail(site_id, f"content:topic:{i['id']}", f"topic stopped after {i.get('attempts')} tries: {FR.redact(i.get('error'), 300) or 'no reason was saved'}", {"title": i.get("title")})
    if not todo: return None if stopped else FR.waiting(site_id, "content", "no approved ideas waiting")
    more = len(line) - len([i for i in todo if i in line])
    if more: FR.waiting(site_id, "content:queue", f"{more} more approved topic{'s' if more > 1 else ''} in line")
    todo, why = plan_limits.trim(site_id, todo)      # the plan's posts per month; approved posts are never held back
    if why: FR.waiting(site_id, "content:plan", why)
    for idea in todo:
        tries = (idea.get("attempts") or 0) + 1
        try: got = plan_status.claim("content_ideas", idea, plan_status.claim_note("Writing", dt.datetime.now(dt.timezone.utc)), {"status": "drafting", "attempts": tries})
        except Exception as e: FR.fail(site_id, f"content:topic:{idea['id']}", e, {"title": idea.get("title")}); print("FAILED", idea["title"], e); continue
        if got is None: print("another run is writing this one:", idea["title"]); continue
        plan_status.mark_idea(idea["id"], "drafting")
        try:
            row = write_one(site, idea, w)
            sb.update("content_ideas", {"id": idea["id"]}, {"status": "drafted", "error": None}); FR.ok(site_id, f"content:topic:{idea['id']}")
            plan_status.mark_idea(idea["id"], "in_review", next((i for i in row["issues"] if str(i).startswith("Needs changes")), None), force=True)
            print("draft ready:", row["title"], "| grade", row["grade"], "| words", row["words"], "| issues", row["issues"])
            if progress: progress()
        except Exception as e:
            print("FAILED", idea["title"], FR.redact(e, 300))
            if isinstance(e, extras.SourceError) and not e.temporary: tries = max(tries, MAX_TRIES); sb.update("content_ideas", {"id": idea["id"]}, {"attempts": tries})      # the same page gives the same answer: stop now and say why
            try:
                if topic_post(idea["id"]): sb.update("content_ideas", {"id": idea["id"]}, {"status": "drafted", "error": None})      # the post was saved, only the last step failed: never write it twice
                else: stop_or_retry(site_id, idea, tries, e, None)
            except Exception as e2: FR.fail(site_id, f"content:topic:{idea['id']}", e, {"title": idea.get("title")}); print("topic state not saved, the next run repairs it:", str(e2)[:150])


def live_check(p, url, static=False, cms=False):
    """After publishing, open the live page and confirm the blog template and a single H1. A hosted platform has its own design and may show a post minutes later:
    there only a success is noted (the check after one day reports an address that does not open)."""
    try:
        h = requests.get(url, params={"nc": os.urandom(3).hex()}, timeout=40).text
        if cms:
            first = re.search(r"<h2[^>]*>(.*?)</h2>", p["html"], re.S | re.I)
            if first and plain(first.group(1)).strip()[:30] in htmlmod.unescape(h): sb.update("content_posts", {"id": p["id"]}, {"issues": (p.get("issues") or []) + ["live check: ok"]})
            else: print("live check: the text does not show at the new address yet")
            return
        probs = []
        if not static and TEMPLATE_MARKER not in h: probs.append("live page does not show the blog template")
        if len(re.findall(r"<h1[ >]", h, re.I)) != 1: probs.append("live page does not have exactly one H1")
        first = re.search(r"<h2[^>]*>(.*?)</h2>", p["html"], re.S | re.I)
        if first and htmlmod.unescape(re.sub(r"<[^>]+>", "", first.group(1))).strip()[:30] not in htmlmod.unescape(h): probs.append("post text not found on the live page")
        note = "live check: " + ("ok" if not probs else "; ".join(probs)); print(note)
        sb.update("content_posts", {"id": p["id"]}, {"issues": (p.get("issues") or []) + [note]})
    except Exception as e:
        print("live check failed:", str(e)[:150])


def first_published(p, w):
    """When this post first went live. A post that is live already (publish_url) keeps that date for ever: from its own row (SQL that sets it back to 'approved' leaves it there),
    else from the publish log, else from the live page itself. None = this is the first time."""
    if not p.get("publish_url"): return None
    if p.get("published_at"): return p["published_at"]
    try:
        r = [x["published_at"] for x in sb.select("publish_log", post_id=f"eq.{p['id']}", select="published_at") if x.get("published_at")]
        if r: return min(r, key=str)
    except Exception as e: print("publish log not read:", str(e)[:100])
    d = w.first_published(p) if hasattr(w, "first_published") else None
    return d + "T12:00:00+00:00" if d else None


def publish_one(site, w, p):
    """Publish ONE approved post, or update it when it is live already. Returns the live URL, or None if skipped (featured image missing). Raises on failure. Only publisher.publish_site calls this."""
    now = dt.datetime.now(dt.timezone.utc).isoformat(); p = {**p, "published_at": first_published(p, w) or now}
    p["issues"] = [i for i in (p.get("issues") or []) if not str(i).startswith(("Needs changes", "publisher gate"))]      # it passed this time
    done = {"status": "published", "published_at": p["published_at"], "error": None}
    cms = getattr(w, "cms", False)
    if getattr(w, "static", False):
        url, notes = w.publish_post(p)
        sb.update("content_posts", {"id": p["id"]}, {**done, "publish_url": url, "issues": p["issues"] + notes, **({"remote_id": p["remote_id"]} if cms and p.get("remote_id") else {})}); p["issues"] = p["issues"] + notes
        if p.get("idea_id"): sb.update("content_ideas", {"id": p["idea_id"]}, {"status": "published"}); plan_status.mark_idea(p["idea_id"], "published")
        print("live:", p["title"], url, notes); live_check(p, url, static=True, **({"cms": True} if cms else {})); return url
    if not p.get("wp_post_id"): raise RuntimeError("The WordPress draft of this post is missing")
    def ok(r):
        if r.status_code in (404, 410): raise RuntimeError("The WordPress draft of this post is missing")
        if not r.ok: raise RuntimeError(f"WordPress {r.status_code} on /posts: {r.text[:200]}")
        return r
    # Text changed in our editor goes to WordPress ONCE per saved edit: `remote_id` remembers which one was sent. A text that was not changed here, or was changed
    # in WordPress after we sent ours (for example while adding the main picture), is never written over.
    sent = f"edit:{p.get('edited_at')}"
    if p.get("edited_at") and p.get("remote_id") != sent:
        ok(requests.post(f"{w.base}/wp-json/wp/v2/posts/{p['wp_post_id']}", auth=w.auth, json={"title": p["title"], "content": p["html"], "excerpt": p.get("meta_description") or ""}, timeout=60))
        try: w.set_seo(p["wp_post_id"], p.get("meta_title"), p.get("meta_description"))
        except Exception as e: p["issues"] = p["issues"] + ["The new Google title was not saved in WordPress: " + str(e)[:80]]
        sb.update("content_posts", {"id": p["id"]}, {"remote_id": sent, "issues": p["issues"]})
    if os.environ.get("FEATURED_REQUIRED", "1") == "1":
        fm = ok(requests.get(f"{w.base}/wp-json/wp/v2/posts/{p['wp_post_id']}", auth=w.auth, params={"context": "edit", "_fields": "featured_media"}, timeout=30)).json().get("featured_media")
        if not fm:
            sb.update("content_posts", {"id": p["id"]}, {"error": "Featured image missing. Add it in WordPress; the post will publish at the next run."}); print("skipped, no featured image:", p["title"]); return None
    r = ok(requests.post(f"{w.base}/wp-json/wp/v2/posts/{p['wp_post_id']}", auth=w.auth, json={"status": "publish"}, timeout=60))
    sb.update("content_posts", {"id": p["id"]}, {**done, "publish_url": r.json().get("link"), "issues": p["issues"]})
    if p.get("idea_id"): sb.update("content_ideas", {"id": p["idea_id"]}, {"status": "published"}); plan_status.mark_idea(p["idea_id"], "published")
    print("published:", p["title"], r.json().get("link")); live_check(p, r.json().get("link")); return r.json().get("link")


def publish(site_id):
    """The owner pressed the button, or the evening run. Everything happens in publisher: one publish path, one set of gates, one daily cap, one log."""
    from . import publisher
    return publisher.publish_now(site_id)


def plan(site_id):
    """Build the topic plan for the next 4 weeks. planner.generate writes its own status row (task 'content_plan')."""
    from . import run, planner
    if run.ensure_site(run.sites()[site_id]).get("mode") == "paused": return FR.waiting(site_id, "content_plan", "site paused: no plan was built")
    before = (FR.latest(site_id, "content_plan") or {}).get("id")
    try: return planner.generate(site_id, 4)
    finally:
        if (FR.latest(site_id, "content_plan") or {}).get("id") != before: FR.handled(site_id, "content_plan")      # already explained: run.each() must not write over it


def _make_row(site_id, token, state, text):
    """Status row of a "make" run. `detail` carries the run's token, so a second run can see that this one is still busy."""
    r = FR.explain_full(text) if text else {}
    return sb.insert("task_status", [{"site_id": site_id, "task": "content_make", "label": FR.label_for("content_make"), "state": state, "reason_code": r.get("code"), "reason_plain": r.get("plain"), "fix_hint": r.get("fix"),
                                      "retry_action": None, "detail": "run " + token}])[0]
def _make_busy(site_id, token, my_id):
    """True when another "make" run for this site started before us and is still alive."""
    now = dt.datetime.now(dt.timezone.utc); runs = {}
    for r in sorted(sb.select("task_status", site_id=f"eq.{site_id}", task="eq.content_make", order="id.desc", limit="100"), key=lambda r: r["id"]):
        if str(r.get("detail") or "").startswith("run "): runs.setdefault(r["detail"], [r["id"], None])[1] = r
    return any(first < my_id and k != "run " + token and last["reason_code"] == "PREPARING" and now - dt.datetime.fromisoformat(str(last["created_at"]).replace("Z", "+00:00")) < dt.timedelta(minutes=MAKE_MINUTES) for k, (first, last) in runs.items())


def pick_topics(site_id, n):
    """Plan items to write next, best first."""
    from . import planner
    if hasattr(planner, "pick"): got = planner.pick(site_id, n)
    else: got = sorted((r for r in sb.select("content_plan", site_id=f"eq.{site_id}", status="eq.suggested")), key=lambda r: (-float(r.get("score") or 0), r["id"]))[:n]
    return [r["id"] if isinstance(r, dict) else r for r in got or []]


def make(site_id):
    """The "Prepare my posts" button: refresh the plan, take the best topics and write them, until as many posts as the owner asked for are waiting to be read.
    Pressing twice makes nothing double: posts to read, topics being written and topics in line all count, and only one run per site works at a time."""
    from . import run, wp, planner, publisher as P
    cfg = run.sites()[site_id]; site = run.ensure_site(cfg)
    if site["mode"] == "paused": return FR.waiting(site_id, "content_make", "site paused: no posts were prepared")
    token = os.urandom(4).hex(); mine = _make_row(site_id, token, "waiting", "preparing posts: 0 of 0 ready")["id"]; FR.handled(site_id, "content_make"); time.sleep(MAKE_PAUSE)
    if _make_busy(site_id, token, mine): sb.update("task_status", {"id": mine}, {"state": "ok", "reason_code": None, "reason_plain": None, "fix_hint": None}); return print("another run is preparing posts for this site")
    end = ("ok", None)
    try:
        wp.client(cfg); recover_topics(site_id); FR.close_finished(site_id)      # a missing login is found before any topic is taken
        want = max(1, min(7, int((P.owner_settings(site_id) or {}).get("prepare_count") or 3)))
        unread = [p for p in sb.select("content_posts", site_id=f"eq.{site_id}") if p.get("status") in ("draft", "needs_changes") and not p.get("publish_url")]
        ideas = lambda: sb.select("content_ideas", site_id=f"eq.{site_id}"); busy = [i for i in ideas() if i.get("status") == "drafting"]
        in_line = lambda: [i for i in ideas() if i.get("status") == "approved" and (i.get("attempts") or 0) < MAX_TRIES]
        room = want - len(unread) - len(busy)
        if room <= 0: end = ("waiting", f"enough posts: {len(unread) + len(busy)} of {want}"); return
        need = room - len(in_line()); plan_error = None; res = None
        if need > 0:
            try: res = planner.generate(site_id, 4)
            except Exception as e: plan_error = e; print("plan not refreshed:", FR.redact(e, 200))      # the planner wrote the card; topics in line are still written
            for pid in pick_topics(site_id, need + 10) if not plan_error else []:
                if need <= 0: break
                try: idea_id = planner.approve(pid)
                except ValueError as e: print("topic left out:", e); continue
                got = sb.select("content_ideas", id=f"eq.{idea_id}")
                if got and got[0].get("status") == "approved" and (got[0].get("attempts") or 0) < MAX_TRIES: need -= 1      # an older topic with the same words may be written already
        todo = min(room, len(in_line())); done = [0]
        if todo:
            def step(): done[0] += 1; _make_row(site_id, token, "waiting", f"preparing posts: {done[0]} of {todo} ready")
            _make_row(site_id, token, "waiting", f"preparing posts: 0 of {todo} ready"); write(site_id, todo, step)
        elif not plan_error and not (res or {}).get("reason"): end = ("waiting", "no new topic to write about")      # with a reason (no files yet) the planner's own row says it
        if plan_error: raise plan_error
    except Exception as e: end = ("failed", e); raise
    finally:
        if end[0] == "failed": FR.fail(site_id, "content_make", end[1], {"domain": site.get("domain")})
        else: _make_row(site_id, token, *end)
        plan_status.sync(site_id, site); FR.handled(site_id, "content_make")


def named(fn, task):
    """run.each() stores a run under the module name of its function: publishing must not write 'ok' over a failed 'content' (writing) card."""
    def f(site_id): return fn(site_id)
    f.__module__ = task; return f
def main(argv):
    from . import run, publisher
    def daily_write(site_id):      # the morning run also fills the autoblog; a button press writes only what was asked for
        n = extras.autoblog(site_id) if os.environ.get("GITHUB_EVENT_NAME") != "workflow_dispatch" else 0
        try: return write(site_id, max(MAX_DRAFTS, n)) if n else write(site_id)
        finally: run.site_agent_daily(site_id)      # after the posts: a long website scan must not hold them up
    cmds = {"write": named(daily_write, "content"), "publish": named(publisher.publish_now, "publisher"), "plan": named(plan, "content_plan"), "make": named(make, "content_make"), "agent": named(run.site_agent, "site_agent")}
    if len(argv) != 2 or argv[0] not in cmds: raise SystemExit("usage: python -m seo_agent.content make|write|publish|plan|agent <site id or all>")
    run.each(argv[1], cmds[argv[0]], kinds=("wordpress", "static", "html", "cms"))


if __name__ == "__main__": main(sys.argv[1:])
