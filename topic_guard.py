"""
topic_guard.py
Decides whether a curiosity repeats something the page already posted.

Source of truth for "already posted" is posted/posted_log.json ONLY.
(The old code also trusted the `posted` flag in curiosities.json, and every
rejected duplicate got that flag too, so the "already posted" set kept growing
until every new item was rejected and nothing got posted.)

Two layers:
  1. lexical_match  - free, local: same title / same subject / shared rare words
  2. gpt_judge      - asks the model whether the candidate is about the same core
                      subject or fact as anything already posted (catches
                      "Particulele Fantoma" vs "Neutrinii Invizibili").
If the model call fails, we fall back to the lexical layer only.
"""

import json
import os
import re
import unicodedata

HISTORY_LIMIT = int(os.getenv("DUP_HISTORY_LIMIT", "600"))   # newest N posts sent to the judge
OPENAI_MODEL  = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

STOPWORDS = {
    "acest", "aceasta", "care", "pentru", "dintr", "dintre", "este",
    "sunt", "poate", "pot", "peste", "unde", "cum", "cel", "cea", "cele", "mai",
    "decat", "doar", "foarte", "atunci", "acum", "tot", "toate", "unei", "unui",
    "this", "that", "with", "from", "have", "been", "were", "their", "about",
    "stiai", "curiozitate", "natura", "lumea", "oamenii", "cercetatorii",
    "intrebat", "vreodata", "exemplu", "uimitor", "fascinant", "incredib",
    "descoper", "transform", "specii", "misterios", "uriase", "uriasa", "uimitoare",
    "geniale", "invizibil", "secret", "ascuns", "ascunse",
    "din", "sub", "cel", "cea", "cei", "ale", "are", "sau", "lui", "lor", "una",
    "unu", "ori", "fel", "noi", "voi", "ele", "the", "and", "lor", "cum", "tot",
    "mai", "pot", "ani", "lumii", "pamantului", "planeta", "uimitoare", "uimitorul",
}

ZOMBIE_HOST_STEMS  = {"zombi", "zombie"}
ZOMBIE_TOPIC_STEMS = {"furnic", "ciuper", "parazi", "ophio", "cordyc"}


# ── Text helpers ─────────────────────────────────────────────────────────────

def fold(text: str) -> str:
    text = unicodedata.normalize("NFD", text or "")
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", text.lower()).strip()


SUFFIXES = ("ilor", "ului", "elor", "ele", "lor", "ul", "ii", "le", "ei", "ea", "a", "e", "i")


def _stem(word: str) -> str:
    for suf in SUFFIXES:
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            word = word[: -len(suf)]
            break
    return word[:6]


def stems(text: str) -> set[str]:
    out = set()
    for word in re.findall(r"[a-z0-9]{3,}", fold(text)):
        if word in STOPWORDS:
            continue
        out.add(_stem(word))
    return out


def topic_stems(item: dict) -> set[str]:
    return stems(item.get("title", "") + " " + item.get("image_text", ""))


def is_zombie_host_story(item: dict) -> bool:
    blob = topic_stems(item) | stems((item.get("caption") or item.get("text") or "")[:180])
    return bool(blob & ZOMBIE_HOST_STEMS) and bool(blob & ZOMBIE_TOPIC_STEMS)


def snippet(caption: str, limit: int = 160) -> str:
    text = re.sub(r"#\S+", "", caption or "")
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


# ── History ──────────────────────────────────────────────────────────────────

def build_history(curiosities: list[dict], posted_log: list[dict]) -> list[dict]:
    """One entry per real Facebook post, enriched with text from curiosities.json."""
    by_id = {c["id"]: c for c in curiosities}
    history = []
    for e in posted_log:
        c = by_id.get(e.get("id"), {})
        history.append({
            "id":         e.get("id"),
            "title":      e.get("title") or c.get("title", ""),
            "subject":    e.get("subject") or c.get("subject", ""),
            "image_text": c.get("image_text", ""),
            "text":       snippet(c.get("caption", "")),
        })
    return history


# ── Layer 1: lexical ─────────────────────────────────────────────────────────

def lexical_match(cand: dict, history: list[dict]) -> dict | None:
    """Return the history item the candidate clearly repeats, else None."""
    c_title  = fold(cand.get("title", ""))
    c_subj   = fold(cand.get("subject", ""))
    c_tstems = stems(cand.get("title", ""))
    c_zombie = is_zombie_host_story(cand)

    for h in history:
        if c_title and c_title == fold(h["title"]):
            return h
        if c_subj and c_subj == fold(h.get("subject", "")):
            return h
        h_tstems = stems(h["title"])
        shared_t = c_tstems & h_tstems
        if len(shared_t) >= 2:
            return h
        # one-word titles: "Penicilina" vs "Descoperirea Penicilinei"
        if shared_t and min(len(c_tstems), len(h_tstems)) == 1 and any(len(s) >= 6 for s in shared_t):
            return h
        if c_zombie and is_zombie_host_story(h):
            return h
    return None


# ── Layer 2: GPT judge ───────────────────────────────────────────────────────

JUDGE_SYSTEM = (
    "You deduplicate posts for a Romanian Facebook page of science curiosities. "
    "A candidate is a DUPLICATE if its core subject or main fact is the same as an "
    "already-posted item, even with a different title, wording or angle. Examples of "
    "duplicates: 'Particulele Fantomă' and 'Neutrinii Invizibili' (both neutrinos); "
    "'Scoica de 507 ani' and 'Scoica nemuritoare' (both Ming the clam); "
    "'Caracatițele Editoare' and 'Caracatițele și ARN-ul' (both octopus RNA editing); "
    "'Ciuperca Zombie' and 'Paraziți Zombi' (both Ophiocordyceps); "
    "'Saturn pe apă' and 'Saturn Plutește' (Saturn would float). "
    "NOT duplicates: different species or phenomena that merely share a category "
    "(two different deep-sea fish, two different volcanoes on different planets). "
    "Answer only with JSON."
)

JUDGE_USER = (
    "Already posted:\n{posted}\n\n"
    "Candidate:\nTitle: {title}\nText: {text}\n\n"
    'Return JSON: {{"subject": "<candidate core subject, 1-4 lowercase English words>", '
    '"duplicate": true or false, "match": <number of the matching posted item or null>}}'
)


def _format_history(history: list[dict]) -> tuple[str, list[dict]]:
    recent = history[-HISTORY_LIMIT:]
    lines = []
    for i, h in enumerate(recent, 1):
        extra = h.get("subject") or h.get("text", "")[:90]
        lines.append(f"{i}. {h['title']} — {extra}")
    return "\n".join(lines) or "(none)", recent


def gpt_judge(cand: dict, history: list[dict], client) -> tuple[bool, str | None, str]:
    """Returns (is_duplicate, matched_title, subject). Raises on API failure."""
    posted_txt, recent = _format_history(history)
    text = cand.get("text") or snippet(cand.get("caption", ""), 300) or cand.get("image_text", "")
    resp = client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[
            {"role": "system", "content": JUDGE_SYSTEM},
            {"role": "user", "content": JUDGE_USER.format(
                posted=posted_txt, title=cand.get("title", ""), text=text)},
        ],
        temperature=0,
        max_tokens=120,
        response_format={"type": "json_object"},
    )
    data = json.loads(resp.choices[0].message.content)
    subject = str(data.get("subject") or "").strip().lower()
    match_title = None
    m = data.get("match")
    if isinstance(m, int) and 1 <= m <= len(recent):
        match_title = recent[m - 1]["title"]
    return bool(data.get("duplicate")), match_title, subject


# ── Public API ───────────────────────────────────────────────────────────────

def make_client():
    key = os.getenv("OPENAI_API_KEY", "")
    if not key:
        return None
    try:
        from openai import OpenAI
        return OpenAI(api_key=key)
    except Exception:
        return None


def check(cand: dict, history: list[dict], client=None) -> tuple[bool, str]:
    """
    Returns (is_duplicate, reason). Also stores cand["subject"] when the judge
    provides one. Lexical first (free), then GPT judge if a client is given.
    """
    hit = lexical_match(cand, history)
    if hit:
        return True, f"similar to posted '{hit['title']}'"
    if client is None:
        return False, "lexical only"
    try:
        dup, match_title, subject = gpt_judge(cand, history, client)
    except Exception as exc:
        print(f"[topic_guard] GPT duplicate check failed ({exc}) — using word check only")
        return False, "lexical only (judge failed)"
    if subject:
        cand["subject"] = subject
        # the judge may say "new" but the subject string is an exact repeat
        same = next((h for h in history if h.get("subject") and fold(h["subject"]) == fold(subject)), None)
        if same:
            return True, f"same subject as posted '{same['title']}' ({subject})"
    if dup:
        return True, f"same topic as posted '{match_title or '?'}' (GPT)"
    return False, "new"
