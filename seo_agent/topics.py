"""Which search phrases deserve a post on a clinic website, how close variants are grouped, and how titles read. Used by planner.py.
No network and no database here: everything is a plain function over text, so every rule can be tested on its own.

  reject(phrase, city)      -> plain reason why this phrase must not become a topic, or None
  classify(phrase)          -> (subject, angle): two phrases with the same pair are the same post
  title_for(...)            -> a natural title of at most 60 characters
  Focus("breast, lipo")     -> .match(phrase)"""
import re

TITLE_MAX = 60

def norm(text): return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", (text or "").lower())).strip()


# ---------------------------------------------------------------- places
CITY_ALIASES = {"gurugram": "gurgaon", "new delhi": "delhi", "bengaluru": "bangalore", "bombay": "mumbai", "calcutta": "kolkata", "madras": "chennai", "trivandrum": "thiruvananthapuram", "cochin": "kochi"}
CITIES = """delhi gurgaon noida ghaziabad faridabad mumbai thane pune nagpur nashik bangalore mysore hyderabad vijayawada visakhapatnam chennai coimbatore madurai kolkata jaipur jodhpur udaipur kota
chandigarh mohali panchkula ludhiana amritsar jalandhar lucknow kanpur varanasi agra meerut allahabad prayagraj dehradun ahmedabad surat vadodara rajkot indore bhopal raipur ranchi patna bhubaneswar guwahati
kochi thiruvananthapuram kozhikode goa rohtak hisar karnal panipat sonipat jammu srinagar shimla siliguri aurangabad""".split()
REGIONS = """kerala punjab haryana rajasthan gujarat maharashtra karnataka telangana bihar jharkhand odisha assam uttarakhand""".split() + ["tamil nadu", "andhra pradesh", "uttar pradesh", "west bengal", "madhya pradesh"]
ABROAD = "turkey dubai thailand bangkok istanbul usa uk canada australia singapore pakistan bangladesh nepal nigeria philippines malaysia indonesia korea mexico london".split()
_PLACE = re.compile(r"\b(" + "|".join(sorted([*CITIES, *CITY_ALIASES, *REGIONS, *ABROAD], key=len, reverse=True)) + r")\b")

def places(text): return {CITY_ALIASES.get(p, p) for p in _PLACE.findall(norm(text))}

def city_in(text):
    """The first Indian city named in a text ('Sector 47, Gurugram' -> 'gurgaon'), or None."""
    return next((c for c in (CITY_ALIASES.get(p, p) for p in _PLACE.findall(norm(text))) if c in CITIES), None)


# ---------------------------------------------------------------- phrases a clinic should not write about
_BREAST = r"(breasts?|brest|boobs?|bust|cup|chest|bobs)"
_SURGICAL = re.compile(r"\b(surgery|surgical|cost|costs|price|implants?|augmentation|reduction|lift|scars?|reconstruction|vs|gyna?ecomastia)\b")
RULES = [
    ("other language", re.compile(r"\b(kaise|kese|kya|kyu|kyon|karne|karna|karen|kaha|kahan|hai|hota|hoti|hote|badhaye|badhane|badhana|badhao|bde|bade|barha\w*|upay|ilaj|ilaaj|dawa|dawai|nuskhe|gharelu|liye|chahie|chahiye|matlab|tarika|"
        r"ghatane|hatane|hataye|ladki|aurat|til|ka|ki|ke|in hindi|hindi|marathi|tamil|telugu|urdu|bengali|kutil|leher|menghilangkan|karena|cara|adalah|cervicales|acrocordones|diagnostico|cirugia|precio)\b"),
     "Not in English, and this website is in English"),
    ("people", re.compile(r"\b(celebrit\w*|actors?|actress(es)?|bollywood|hollywood|kardashian|influencers?|heroines?|famous|dr [a-z]+)\b"), "About a person or a celebrity, not about a treatment"),
    ("medicine", re.compile(r"\b(ozempic|wegovy|mounjaro|zepbound|saxenda|semaglutide|tirzepatide|liraglutide|orlistat|botox|dysport|finasteride|minoxidil|dutasteride|tamoxifen|clomid|anastrozole|letrozole|dianabol|trenbolone|clenbuterol|"
        r"testosterone|isotretinoin|accutane|steroids?|sarms?|creatine|tablets?|pills?|capsules?|medicines?|medications?|drugs?|creams?|ointments?|supplements?)\b"), "About medicines, drugs or steroids, which this website should not promote"),
    ("bodybuilding", re.compile(r"\b(bodybuild\w*|gym)\b"), "A bodybuilding search, not a patient choosing a treatment"),
    ("sexual", re.compile(r"\b(sex|sexy|sexual\w*|press|pressing|pressed|massag\w*|husband|kissing|sucking|sleeping|playing|nude|naked|hymen|virgin\w*|tits|busty|big boobs?|bigger boobs?)\b|\bboobs?\b(?! (job|surgery|reduction|lift))"),
     "Slang or a sexual search, not right for a clinic website"),
    ("home remedy", re.compile(r"\b(home remed\w*|at home|naturally|natural(ly)? (ways?|methods?)|exercises?|yoga|diet|foods?|oils?|posture|overnight|instantly|fast|quickly|tips to|without surgery at home|get rid of|how to stitch)\b|\bin \d+ (days?|weeks?|months?)\b"),
     "A home-remedy or quick-result search; a clinic cannot promise that"),
    ("size promise", re.compile(r"\b(increas\w*|increse|grow\w*|growth|bigger|enlarg\w*|enhanc\w*|expansion|gain|get big|make|become)\b.*\b" + _BREAST + r"\b|\b" + _BREAST + r"\b.*\b(increas\w*|increse|grow\w*|growth|bigger|enlarg\w*|enhanc\w*|expansion|big)\b"),
     "A 'make it bigger' search, not a patient choosing an operation"),
    ("definition", re.compile(r"\b(meaning|definition|full form|synonyms?|pronunciation|wikipedia|spelling)\b|^what (is|are) (an? |the )?\w+$"), "Only asks what a word means"),
    ("product brand", re.compile(r"\b(motiva|mentor|allergan|natrelle|polytech|sebbin)\b"), "About a product brand"),
    ("not our service", re.compile(r"\b(government|govt|free|jobs?|salary|course|training|images?|photos?|pics?|pictures|videos?|youtube|reddit|quora|pdf|ppt|icd|code)\b(?<!boob job)(?<!nose job)"), "Not something a patient of this clinic is looking for"),
]

def reject(phrase, city=None):
    """Plain reason, or None. `city` = the clinic's own city (lower case), None when we do not know it."""
    raw = phrase or ""
    if re.search(r"[^\x00-\x7f]", raw) and re.search(r"[^\W\d_a-zA-Z\u00c0-\u024f]", raw): return RULES[0][2]
    k = norm(raw)
    other = places(k) - ({city} if city else set())
    if other:
        name = " and ".join(sorted(o.title() for o in other))
        return f"About another place ({name}), not {city.title()}" if city else f"Names a place ({name}), and we do not know which city this clinic is in"
    for name, rx, why in RULES:
        if not rx.search(k): continue
        if name == "size promise" and _SURGICAL.search(k): continue
        return why
    return None


# ---------------------------------------------------------------- subjects of a plastic / cosmetic surgery clinic
# key, name (the condition or operation), name of the operation (used with cost, recovery, risks, scars), pattern, title when no angle is asked.
# First match wins, so narrower subjects come first.
SUBJECTS = [(k, n, o, re.compile(rx), t) for k, n, o, rx, t in [
    ("lesion types", "Moles, Skin Tags and Warts", "Mole, Skin Tag and Wart Removal", r"(?=.*\b(moles?|skin tags?)\b)(?=.*\bwarts?\b)|(?=.*\bmoles?\b)(?=.*\bskin tags?\b)", "Mole, Skin Tag or Wart: How to Tell the Difference"),
    ("eyelid bumps", "Xanthelasma, Milia and Syringoma", "Xanthelasma Removal", r"(?=.*\b(xanthelasma|cholesterol deposits?|syringoma)\b)(?=.*\b(milia|syringoma)\b)(?=.*\bvs\b)", "Xanthelasma, Milia or Syringoma: How to Tell"),
    ("axillary breast", "Axillary Breast Tissue", "Axillary Breast Surgery", r"\b(axillary|accessory breast|armpit (fat|breast|bulge)|underarm fat|tail of spence|breast tissue (in|under) (the )?armpit)\b|breast.*armpit", "Axillary Breast Tissue: Causes and Treatment Options"),
    ("fat transfer breast", "Breast Augmentation With Fat Transfer", "Fat Transfer Breast Augmentation", r"(?=.*\bfat (transfer|grafting)\b)(?=.*\bbreast\b)", "Fat Transfer Breast Augmentation: Who It Suits"),
    ("breast reconstruction", "Breast Reconstruction", "Breast Reconstruction", r"\bbreast reconstruct\w*", "Breast Reconstruction: Your Options After Mastectomy"),
    ("breast reduction", "Breast Reduction", "Breast Reduction Surgery", r"\b(breast|boob)s? (size )?reduc\w*|\breduction mammoplasty\b|\breduce breast", "Breast Reduction Surgery: Who It Suits"),
    ("gigantomastia", "Gigantomastia", "Breast Reduction for Gigantomastia", r"\b(gigantomastia|macromastia)\b", "Gigantomastia: When Is Breast Reduction Considered?"),
    ("heavy breasts", "Heavy Breasts", "Breast Reduction Surgery", r"\bheavy breasts?\b", "Heavy Breasts and Back Pain: When Is Surgery an Option?"),
    ("breast lift", "Breast Lift", "Breast Lift", r"\b(breast|boob) lift\w*|\bmastopexy\b|\bsagging breasts?\b", "Breast Lift Surgery: Who It Suits and What to Expect"),
    ("breast asymmetry", "Uneven Breasts", "Breast Asymmetry Surgery", r"\b(asymmetr\w*|uneven)\b.*\bbreasts?\b|\bbreasts?\b.*\b(asymmetr\w*|uneven)\b", "Uneven Breasts: What Is Normal and When to Treat It"),
    ("breast augmentation", "Breast Augmentation", "Breast Augmentation", r"\bbreast (augmentation|implants?|enlargement surgery|silicone)\b|\b(boob job|silicone implants?|augmentation mammoplasty)\b", "Breast Augmentation: Who It Suits and What to Expect"),
    ("puffy nipples", "Puffy Nipples in Men", "Puffy Nipple Surgery", r"(?=.*\bpuffy nipples?\b)(?=.*\b(m[ae]n|male|gyna?ecomastia)\b)(?!.*\b(cost|price)\b)", "Puffy Nipples in Men: Could It Be Gynecomastia?"),
    ("gynecomastia", "Gynecomastia", "Gynecomastia Surgery", r"\b(gyna?ecomastia|gyno|male breast|man boobs)\b|\bpuffy nipples? surgery\b", "Gynecomastia: When Is Surgery an Option?"),
    ("double chin", "Double Chin", "Double Chin Liposuction", r"\b(double chin|submental)\b", "Double Chin Liposuction: Who It Suits"),
    ("liposuction", "Liposuction", "Liposuction", r"\b(liposuction|lipo|liposculpture)\b", "Liposuction: Who It Suits and What It Cannot Do"),
    ("tummy tuck", "Tummy Tuck", "Tummy Tuck", r"\b(tummy tuck|abdominoplasty|panniculectomy|diastasis recti)\b", "Tummy Tuck: Who It Suits and What to Expect"),
    ("septorhinoplasty", "Septorhinoplasty", "Septorhinoplasty", r"\bsepto ?rhinoplasty\b", "Septorhinoplasty: Who It Suits and What to Expect"),
    ("rhinoplasty", "Rhinoplasty", "Rhinoplasty", r"\b(rhinoplasty|nose (job|surgery|plastic surgery|reshaping|correction))\b", "Rhinoplasty: Who It Suits and What to Expect"),
    ("eye bags", "Under-Eye Bags", "Eye Bag Surgery", r"\beye (bags?|fat)\b", "Eye Bag Removal: When Is Surgery the Right Choice?"),
    ("eyelid surgery", "Eyelid Surgery", "Eyelid Surgery", r"\b(blepharoplasty|(eyelid|double eyelid) surgery|droopy eyelids?)\b", "Eyelid Surgery: Who It Suits and What to Expect"),
    ("otoplasty", "Prominent Ears", "Ear Reshaping Surgery", r"\b(otoplasty|(prominent|protruding) ears?|ear (plastic|reshaping|correction) ?(surgery)?)\b", "Prominent Ears: When Is Otoplasty an Option?"),
    ("ear keloid", "Ear Keloid", "Ear Keloid Treatment", r"(?=.*\bkeloids?\b)(?=.*\b(ears?|earlobes?|piercing)\b)", "Ear Keloid After Piercing: Treatment Options"),
    ("keloid", "Keloid", "Keloid Treatment", r"\bkeloids?\b", "Keloid Scars: Treatment Options and Recurrence"),
    ("earlobe repair", "Earlobe Repair", "Earlobe Repair", r"\bear ?lobe|\bear (hole|stitching)\b", "Torn Earlobe Repair: What to Expect"),
    ("dimple surgery", "Dimple Surgery", "Dimple Surgery", r"\bdimples?\b", "Dimple Surgery: What to Know Before You Decide"),
    ("lip reduction", "Lip Reduction", "Lip Reduction Surgery", r"\blips? reduc\w*", "Lip Reduction Surgery: Who It Suits"),
    ("scar revision", "Scar Revision", "Scar Revision Surgery", r"\bscar (revision|removal|surgery)\b", "Scar Revision Surgery: What It Can and Cannot Do"),
    ("lipoma", "Lipoma", "Lipoma Removal", r"\blipomas?\b", "Lipoma Treatment: When Does It Need Removal?"),
    ("mole removal", "Mole Removal", "Mole Removal", r"\bmoles?\b", "Face Mole Removal: Laser or Surgical Excision?"),
    ("skin tags", "Skin Tags", "Skin Tag Removal", r"\bskin tags?\b", "Skin Tags on the Neck: Causes and Removal Options"),
    ("xanthelasma", "Xanthelasma", "Xanthelasma Removal", r"\bxanthelasma\b", "Xanthelasma: Removal Options and Recurrence"),
    ("labiaplasty", "Labiaplasty", "Labiaplasty", r"\b(labiaplasty|labia\w* (minora )?(surgery|reduction))\b", "Labiaplasty: When Do Women Consider It?"),
    ("hair transplant", "Hair Transplant", "Hair Transplant", r"\b(hair (transplant\w*|restoration)|fue|fut)\b", "Hair Transplant: Who It Suits and What to Expect"),
    ("hair prp", "PRP for Hair Loss", "PRP Hair Treatment", r"\b(prp|gfc)\b", "PRP for Hair Loss: Who It Suits"),
    ("facelift", "Facelift", "Facelift", r"\b(face ?lift|rhytidectomy)\b", "Facelift: Who It Suits and What to Expect"),
    ("arm lift", "Arm Lift", "Arm Lift Surgery", r"\b(arm lift|brachioplasty)\b", "Arm Lift Surgery: Who It Suits"),
    ("mommy makeover", "Mommy Makeover", "Mommy Makeover", r"\bmommy makeover\b", "Mommy Makeover: Who It Suits and When to Wait"),
]]
NEEDS_OWN_PAGE = {"hair transplant", "hair prp"}      # not every plastic surgeon does these: only when our own pages mention it
_BY_KEY = {s[0]: s for s in SUBJECTS}

# What the patient wants to know. First match wins. (angle, pattern, how useful it is for somebody deciding on surgery, post type)
ANGLES = [(a, re.compile(rx), v, p) for a, rx, v, p in [
    ("cost", r"\b(costs?|prices?|pricing|fees?|charges?|how much)\b", 1.0, "cost"),
    ("comparison", r"\b(vs|versus|difference|differences|compared?|or (chest|armpit) fat|fat or)\b", 0.9, "comparison"),
    ("harm", r"\b(dangerous|harmful|cancer\w*)\b", 0.9, "faq"),
    ("risks", r"\b(side effects?|risks?|complications?|safe|safety|fail\w*|gone wrong|warning signs?)\b", 1.0, "faq"),
    ("scars", r"\bscars?\b", 0.95, "recovery"),
    ("recovery", r"\b(recovery|healing|aftercare|after care|downtime|(days?|weeks?|months?) after|week by week)\b", 1.0, "recovery"),
    ("grades", r"\b(grades?|stages?)\b", 0.8, "explainer"),
    ("goes away", r"\b(goe?s? away|go on its own|permanent|come back|recur\w*)\b", 0.8, "faq"),
    ("men", r"\b(for men|male|men)\b", 0.8, "guide"),
]]
OVERVIEW = ("overview", 0.85, "guide")

def subject(phrase):
    k = norm(phrase); return next((s[0] for s in SUBJECTS if s[3].search(k)), None)

def angle(phrase, subj=None):
    k = norm(phrase)
    if subj == "scar revision": k = re.sub(r"\bscars?\b", "", k)
    if subj in ("lesion types", "eyelid bumps"): return OVERVIEW
    for a, rx, v, p in ANGLES:
        if a == "men" and subj in ("gynecomastia", "puffy nipples"): continue
        if a == "scars" and subj in ("keloid", "ear keloid"): continue
        if rx.search(k): return a, v, p
    return OVERVIEW

def sides(phrase):
    """'prp vs gfc which is better' -> ('prp', 'gfc'); None when it does not name two things."""
    k = norm(phrase)
    m = re.search(r"^(?:what is the )?differences? between (.+?) and (.+)$", k) or re.search(r"^(.+?) (?:vs|versus|or) (.+)$", k)
    if not m: return None
    a, b = (re.sub(r"\b(which|what|is better|better|difference|differences|in india|india)\b", "", x) for x in m.groups())
    a, b = norm(a), norm(b); return (a, b) if a and b and a != b else None

def classify(phrase):
    """(subject, angle) or None when the phrase does not name a treatment we know."""
    s = subject(phrase)
    if not s: return None
    a = angle(phrase, s)[0]
    if a == "comparison":
        ab = sides(phrase)
        if not ab: return s, "overview"
        other = sorted({subject(x) or norm(x) for x in ab})
        return s, "comparison: " + " / ".join(other)
    return s, a

def value(phrase, subj=None): return angle(phrase, subj)[1]
def post_type(phrase, subj=None): return angle(phrase, subj)[2]

def is_plastic(text): return bool(re.search(r"(?i)plastic|cosmetic|aesthetic|liposuction", text or ""))


# ---------------------------------------------------------------- focus words
# Generic patient vocabulary for the areas an owner is likely to type. Keep it small: a missing word only means the owner types it himself.
SYNONYMS = {
    "breast": {"boob", "bust", "implant", "mammoplasty", "mastopexy", "axillary", "armpit", "gigantomastia", "macromastia"},
    "nose": {"rhinoplasty", "septorhinoplasty", "septoplasty"}, "tummy": {"abdominoplasty", "panniculectomy", "abdominal"},
    "eye": {"eyelid", "blepharoplasty"}, "ear": {"earlobe", "otoplasty"}, "hair": {"fue", "fut", "prp", "gfc"},
    "gynecomastia": {"gynaecomastia", "gyno"}, "liposuction": {"lipo", "liposculpture"}, "skin": {"mole", "keloid", "lipoma", "scar", "wart", "xanthelasma"},
}
_FILLER = {"surgery", "surgerie", "treatment", "cosmetic", "plastic", "procedure", "operation", "and", "of", "the", "for", "in", "related", "topic", "only", "all", "post", "about"}

def _words(text): return {w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in norm(text).split()}

class Focus:
    """The owner's focus words. Empty = everything. Each comma part is one focus; a phrase must fit at least one of them."""
    def __init__(self, text):
        self.terms = [w for w in (_words(p) - _FILLER for p in re.split(r"[,;\n]+", text or "")) if w]
        self.text = ", ".join(p.strip() for p in re.split(r"[,;\n]+", text or "") if p.strip()) if self.terms else ""
    def __bool__(self): return bool(self.terms)
    def _hit(self, word, have):
        group = next(({k} | v for k, v in SYNONYMS.items() if word == k or word in v and k != "breast"), {word} | SYNONYMS.get(word, set()))
        found = have & group
        return bool(found) and not (found == {"implant"} and have & {"dental", "tooth", "teeth", "hair", "hip", "knee", "chin", "cheek"})
    def match(self, phrase):
        have = _words(phrase); return not self.terms or any(all(self._hit(w, have) for w in t) for t in self.terms)


# ---------------------------------------------------------------- titles
ACRONYMS = {"fue", "fut", "prp", "gfc", "ivf", "mri", "ct", "uk", "usa", "gst", "seo", "pcos", "uti", "acl", "dhi", "gp"}
SMALL = {"a", "an", "the", "in", "on", "of", "for", "to", "and", "or", "vs", "at", "by", "with"}

def title_case(kw):
    words = norm(kw).split()
    return " ".join(w.upper() if w in ACRONYMS else (w if (i and w in SMALL) else w.capitalize()) for i, w in enumerate(words))

# Several endings per angle, so a plan with four cost posts does not repeat itself. {o} operation, {n} name, {c} " in City" or "".
ENDINGS = {
    "cost": ["{o} Cost{c}: What You Pay For", "{o} Cost{c}: What Changes the Price", "{o} Cost{c}: What the Quote Includes", "{o} Cost{c}: Questions to Ask First", "{o} Cost{c}: Why Prices Differ"],
    "risks": ["{o} Risks and Side Effects: What to Know First", "{o}: Risks to Discuss With Your Surgeon"],
    "harm": ["{n}: When Should a Doctor Check It?"],
    "scars": ["{o} Scars: Where They Sit and How They Heal", "{o} Scars: What to Expect Over Time"],
    "recovery": ["{o} Recovery: What to Expect Week by Week", "{o} Recovery: Planning Your Time Off"],
    "grades": ["{n} Grades: What Each One Means for Treatment"],
    "goes away": ["{n}: Does It Go Away on Its Own?"],
    "men": ["{o} for Men: What Is Different?"],
}
GENERIC = {"cost": ["{k}: What You Pay For", "{k}: What Changes the Price"], "comparison": ["{k}: How They Differ"], "how-to": ["{k}: What to Know First"], "symptoms": ["{k}: When to See a Doctor", "{k}: What to Look For"],
           "recovery": ["{k}: What to Expect"], "explainer": ["{k}? A Clear Explanation"], "faq": ["{k}: Common Questions Answered"], "guide": ["{k}: What to Know Before You Decide", "{k}: What to Know"], "list": ["{k}: What to Know"]}

def _fit(options, used=()):
    ok = [t for t in options if len(t) <= TITLE_MAX]
    return next((t for t in ok if t.split(":")[-1].strip() not in used), ok[0] if ok else None)

def title_for(phrase, ptype="guide", city=None, used=(), known=True):
    """At most 60 characters. The city is only added when we know it, and only to cost posts. `used` = endings already in this plan."""
    key = classify(phrase) if known else None
    c = f" in {city.title()}" if city else ""
    if key:
        k, name, op, _, overview = _BY_KEY[key[0]]; a = key[1]
        if k == "breast augmentation" and re.search(r"\bimplants?\b", norm(phrase)): op = "Breast Implant Surgery" if a in ("cost", "recovery", "risks") else "Breast Implant"
        if a == "overview": return overview
        if a.startswith("comparison"):
            if k == "gynecomastia" and "fat" in norm(phrase): return "Gynecomastia or Chest Fat: How to Tell the Difference"
            if k == "axillary breast" and "fat" in norm(phrase): return "Axillary Breast Tissue or Armpit Fat: How to Tell"
            x, y = (title_case(s) for s in sides(phrase)); return _fit([f"{x} vs {y}: How They Differ and Who They Suit", f"{x} vs {y}: How They Differ", f"{x} vs {y}"]) or overview
        opts = [t.format(o=op, n=name, c=c) for t in ENDINGS[a]]
        t = _fit(opts, used) or (_fit([t.format(o=op, n=name, c="") for t in ENDINGS[a]], used) if c else None)
        return t or _fit([f"{op} {a.title()}"]) or overview
    kw = title_case(phrase)
    t = _fit([x.format(k=kw) for x in GENERIC.get(ptype, GENERIC["guide"])], used) or _fit([kw])
    return t or kw[:TITLE_MAX].rsplit(" ", 1)[0]
