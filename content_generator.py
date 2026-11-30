"""
content_generator.py
Full AI pipeline for Stiai Ca?:
  1. GPT-4o-mini picks a topic and writes:
       - title           : 1-3 word heading
       - image_text      : 5-6 sentences that appear ON the image
       - caption         : full post text with hashtags
       - image_prompt    : detailed DALL-E 3 prompt for the background photo
  2. DALL-E 3 generates a beautiful photo matching the curiosity
  3. Both are saved and added to curiosities.json

Usage:
  python content_generator.py              # generate 1 (auto topic)
  python content_generator.py --count 5   # generate 5
  python content_generator.py --topic "Vulturul Plesuv"
  python content_generator.py --list-topics
"""

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv()

try:
    from openai import OpenAI
except ImportError:
    sys.exit("[content_generator] Run: pip install openai")

BASE_DIR         = Path(__file__).parent
CURIOSITIES_FILE = BASE_DIR / "content" / "curiosities.json"
TOPICS_FILE      = BASE_DIR / "content" / "topics.json"
IMAGES_DIR       = BASE_DIR / "assets" / "images"

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL   = os.getenv("OPENAI_MODEL", "gpt-4o-mini")

MIN_IMAGE_TEXT_CHARS     = 28
MAX_IMAGE_TEXT_CHARS     = 90
MIN_IMAGE_TEXT_SENTENCES = 1
MAX_IMAGE_TEXT_SENTENCES = 1
TARGET_IMAGE_TEXT_LINES  = 3


def count_sentences(text: str) -> int:
    return len([p for p in re.split(r"[.!?…]+", text) if p.strip()])


def image_text_is_short(text: str) -> bool:
    text = (text or "").strip()
    return (
        len(text) < MIN_IMAGE_TEXT_CHARS
        or count_sentences(text) < MIN_IMAGE_TEXT_SENTENCES
    )


def image_text_is_long(text: str) -> bool:
    text = (text or "").strip()
    return len(text) > MAX_IMAGE_TEXT_CHARS or count_sentences(text) > MAX_IMAGE_TEXT_SENTENCES


def image_text_needs_rewrite(text: str) -> bool:
    return image_text_is_short(text) or image_text_is_long(text)


def clamp_image_text(text: str) -> str:
    text = (text or "").strip().replace("!", "")
    text = re.sub(r"\s+", " ", text).strip(" .,;:")
    if len(text) <= MAX_IMAGE_TEXT_CHARS:
        return text
    return text[: MAX_IMAGE_TEXT_CHARS].rsplit(" ", 1)[0].rstrip(" .,;:")


def rewrite_image_text(title: str, current_text: str, client: OpenAI) -> str:
    """Rewrite on-image text into one short, grammatically correct Romanian headline."""
    print(f"  [GPT] Rewriting image_text for: {title} ...", flush=True)
    resp = client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"Corecteaza gramatical textul de pe imagine despre {title}.\n"
                    f"Pastreaza acelasi fapt. Nu inventa informatii noi.\n"
                    f"Text actual: {current_text}\n\n"
                    "REGULI STRICTE:\n"
                    "- Exact O propozitie naturala, 8-14 cuvinte, maxim 90 de caractere\n"
                    "- Romana vorbita corect: subiect + predicat + complement\n"
                    "- Foloseste DOAR verbe reale din DEX (erup, nu erupeaza; "
                    "contin, nu conțineaza; zboara, nu zboraza)\n"
                    "- Acord corect: vulcanii erup, ciuperca controleaza, rechinul traieste\n"
                    "- Diacritice obligatorii\n"
                    "- Fara semne de exclamatie, fara ghilimele, fara punct final\n"
                    "Exemple corecte:\n"
                    "Pe Enceladus, vulcanii de gheata erup cu 800 km/h\n"
                    "Masa protonului vine aproape tot din energie\n"
                    "Papagalii de recif isi lovesc rivalii cu fruntea\n\n"
                    "Returneaza EXCLUSIV JSON: {\"image_text\": \"titlul corect\"}"
                ),
            },
        ],
        temperature=0.3,
        max_tokens=200,
        response_format={"type": "json_object"},
    )
    text = json.loads(resp.choices[0].message.content.strip())["image_text"].strip()
    return clamp_image_text(text)


def expand_image_text(title: str, current_text: str, client: OpenAI) -> str:
    """Backwards-compatible alias."""
    return rewrite_image_text(title, current_text, client)

# ── Prompts ───────────────────────────────────────────────────────────────────

SYSTEM_PROMPT = (
    "Esti un redactor nativ de limba romana pentru pagina Facebook Stiai Ca? — o pagina "
    "educativa care publica curiozitati UIMITOARE: spatiu, ocean adanc, fizica, recorduri "
    "naturale, animale extreme, fenomene bizare, descoperiri stiintifice, corpul uman. "
    "Scrii continut captivant, cu fapte concrete (numere, recorduri, comparatii). "
    "GRAMATICA ESTE OBLIGATORIE: romana literara corecta — acord subiect-predicat, "
    "conjugari reale (nu forme inventate), diacritice, gen, numar, caz. "
    "Nu calchiaza engleza. Nu folosi semne de exclamatie in titlurile de pe imagine. "
    "Nu folosesti niciodata linkuri externe sau referinte la alte site-uri. "
    "IMPORTANT: Nu folosi ghilimele duble in interiorul valorilor JSON."
)

USER_PROMPT_TEMPLATE = (
    "Genereaza o curiozitate UIMITOARE pentru pagina Facebook Stiai Ca? despre: {topic}\n\n"
    "IMPORTANT: Faptele trebuie sa fie SOCANTE, SURPRINZATOARE — genul de lucru care face "
    "oamenii sa opreasca scroll-ul. Include NUMERE CONCRETE, comparatii vizuale, recorduri.\n\n"
    "Returneaza EXCLUSIV un obiect JSON valid cu exact aceste campuri (fara text in afara JSON-ului):\n\n"
    "{{\n"
    '  "title": "Titlu scurt si puternic, 1-4 cuvinte, ex: Rechinul Nemuritor",\n'
    '  "image_text": "UN SINGUR titlu de imagine, 8-14 cuvinte, maxim 90 caractere. '
    'Romana literara CORECTA (acord, conjugari reale, diacritice). Fapt concret cu un numar '
    'daca e posibil. Fara semne de exclamatie, fara ghilimele, fara punct final. '
    'Exemplu: Pe Enceladus, vulcanii de gheata erup cu 800 km/h",\n'
    '  "caption": "Textul complet al postarii Facebook — un mini-articol educational CAPTIVANT. '
    'Incepe cu un HOOK puternic (intrebare retorica sau fapt socant). '
    'Scrie 8-10 paragrafe, fiecare cu 4-6 propozitii (minim 800 cuvinte total). '
    'Include: introducere care agata, fapte detaliate cu numere si comparatii, '
    'context stiintific accesibil, curiozitati bonus surprinzatoare, concluzie memorabila. '
    'La final adauga 8-12 hashtag-uri relevante. Fara ghilimele interioare.",\n'
    '  "image_prompt": "A detailed English prompt for gpt-image-1. Create a VISUALLY STRIKING '
    'photograph related to {topic}. IMPORTANT COMPOSITION RULES: '
    'DO NOT just show the subject in a centered close-up staring at the camera every time. '
    'Instead, VARY the composition creatively — use one of these approaches: '
    '(1) action shot showing the subject DOING something interesting, '
    '(2) dramatic wide-angle showing scale or environment, '
    '(3) unexpected angle (from below, above, macro detail, cross-section), '
    '(4) the subject interacting with its environment in a surprising way, '
    '(5) a visual that reveals the WOW fact itself (e.g. size comparison, the phenomenon in action). '
    'The image should make someone STOP scrolling — it should look unusual, not like a stock photo. '
    'The subject must occupy the UPPER 60% of the frame. The LOWER 40% must be darker/blurred/simple '
    'for text overlay. Specify: exact subject, creative angle, environment, cinematic lighting. '
    'End with: professional photography, 4:5 portrait ratio, no text, no watermarks, no labels."\n'
    "}}"
)


# ── State helpers ─────────────────────────────────────────────────────────────

def load_curiosities() -> list:
    if CURIOSITIES_FILE.exists():
        with open(CURIOSITIES_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    return []


def save_curiosities(data: list) -> None:
    with open(CURIOSITIES_FILE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def load_topics() -> list:
    if TOPICS_FILE.exists():
        with open(TOPICS_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    return []


def make_id(title: str, existing: set) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", title.lower().strip())[:30].strip("-")
    n, candidate = 1, f"{base}-001"
    while candidate in existing:
        n += 1
        candidate = f"{base}-{n:03d}"
    return candidate


def known_items(curiosities: list) -> list[dict]:
    """Everything we must not repeat: real Facebook posts + items waiting in the queue."""
    import topic_guard
    log = []
    log_path = BASE_DIR / "posted" / "posted_log.json"
    if log_path.exists():
        with open(log_path, encoding="utf-8") as fh:
            log = json.load(fh)
    history = topic_guard.build_history(curiosities, log)
    posted_ids = {e.get("id") for e in log}
    for c in curiosities:
        if c["id"] not in posted_ids and not c.get("skipped"):
            history.append({
                "id": c["id"], "title": c.get("title", ""), "subject": c.get("subject", ""),
                "image_text": c.get("image_text", ""),
                "text": topic_guard.snippet(c.get("caption", "")),
            })
    return history


def pick_topic(topics: list, curiosities: list, tried: set | None = None) -> str:
    """Random topic from topics.json that was never used and doesn't look like a known item."""
    import random
    import topic_guard
    tried = tried or set()
    used = {topic_guard.fold(c.get("topic", "")) for c in curiosities if c.get("topic")}
    used |= {topic_guard.fold(c.get("title", "")) for c in curiosities}
    known = known_items(curiosities)
    unused = [
        t for t in topics
        if topic_guard.fold(t) not in used
        and t not in tried
        and not topic_guard.lexical_match({"title": t}, known)
    ]
    return random.choice(unused) if unused else None


DISCOVER_TOPICS_PROMPT = (
    "Esti un cercetator de curiozitati stiintifice. Genereaza {count} subiecte UIMITOARE "
    "si FASCINANTE pentru o pagina de Facebook numita Stiai Ca?\n\n"
    "REGULI:\n"
    "- Fiecare subiect trebuie sa fie SOCANT, SURPRINZATOR — genul care opreste scroll-ul\n"
    "- Acopera domenii DIVERSE: spatiu, ocean adanc, fizica, biologie extrema, recorduri "
    "naturale, fenomene bizare, corpul uman, geologie, chimie, tehnologie naturala\n"
    "- Include FAPTE CONCRETE cu numere (adancimi, temperaturi, dimensiuni, varste)\n"
    "- NU reformula acelasi subiect cu alt titlu "
    "(ex: daca ai avut Ciuperca Zombie, nu mai genera Paraziti Zombi sau Ophiocordyceps)\n"
    "- NU repeta aceste subiecte deja folosite:\n{used}\n\n"
    "Returneaza EXCLUSIV un JSON valid: {{\"topics\": [\"subiect 1\", \"subiect 2\", ...]}}"
)


def discover_topics(client: OpenAI, curiosities: list, count: int = 20) -> list[str]:
    """Ask GPT to discover fresh, fascinating topics we haven't covered yet."""
    # Real posted + queued titles (the old code sent 80 alphabetically-last titles,
    # so GPT kept proposing topics that were already posted).
    known = known_items(curiosities)
    used_summary = ", ".join(k["title"] for k in known[-400:] if k.get("title")) or "niciunul"
    print(f"  [GPT] Discovering {count} new topics ...", flush=True)

    resp = client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": DISCOVER_TOPICS_PROMPT.format(count=count, used=used_summary),
            },
        ],
        temperature=1.0,
        max_tokens=2000,
        response_format={"type": "json_object"},
    )

    data = json.loads(resp.choices[0].message.content.strip())
    new_topics = data.get("topics", [])
    if new_topics:
        existing_topics = load_topics()
        existing_topics.extend(new_topics)
        save_topics(existing_topics)
        print(f"  [GPT] Added {len(new_topics)} new topics to topics.json")
    return new_topics


def save_topics(data: list) -> None:
    with open(TOPICS_FILE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


# ── Step 1: GPT writes the curiosity ──────────────────────────────────────────

def gpt_generate(topic: str, client: OpenAI) -> dict:
    print(f"  [GPT] Writing curiosity about: {topic} ...", flush=True)

    resp = client.chat.completions.create(
        model=OPENAI_MODEL,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user",   "content": USER_PROMPT_TEMPLATE.format(topic=topic)},
        ],
        temperature=0.85,
        max_tokens=2500,
        response_format={"type": "json_object"},
    )

    raw = resp.choices[0].message.content.strip()

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        # Try to salvage by removing problematic inner quotes
        cleaned = re.sub(r'(?<!\\)"(?![,\}\]:\s])', "'", raw)
        data = json.loads(cleaned)

    required = {"title", "image_text", "caption", "image_prompt"}
    missing  = required - data.keys()
    if missing:
        raise ValueError(f"GPT response missing fields: {missing}")

    if image_text_is_short(data["image_text"]):
        raise ValueError(
            f"image_text too short ({len(data['image_text'])} chars, "
            f"{count_sentences(data['image_text'])} sentences)"
        )
    if image_text_is_long(data["image_text"]):
        raise ValueError(
            f"image_text too long ({len(data['image_text'])} chars) — max {MAX_IMAGE_TEXT_CHARS}"
        )

    data["image_text"] = clamp_image_text(data["image_text"])

    return data


# ── Step 2: DALL-E 3 generates the background image ───────────────────────────

def dalle_generate(image_prompt: str, save_path: Path, client: OpenAI) -> str:
    print(f"  [DALL-E] Generating image ...", flush=True)

    IMAGES_DIR.mkdir(parents=True, exist_ok=True)

    resp = client.images.generate(
        model="gpt-image-1",
        prompt=image_prompt,
        size="1024x1536",   # Portrait — closest to our 4:5 target
        quality="medium",
        n=1,
    )

    import base64
    # gpt-image-1 returns base64 by default
    b64 = resp.data[0].b64_json
    if b64:
        img_data = base64.b64decode(b64)
    else:
        image_url = resp.data[0].url
        img_data  = requests.get(image_url, timeout=60).content
    save_path.write_bytes(img_data)
    print(f"  [DALL-E] Saved to {save_path.name} ({len(img_data)//1024} KB)")
    return str(save_path)


# ── Full pipeline ─────────────────────────────────────────────────────────────

def generate_curiosities(count: int = 1, topic: str = None) -> list:
    """
    Generate *count* curiosities (text + DALL-E image) and append to curiosities.json.
    Returns the list of newly added entries.
    """
    if not OPENAI_API_KEY:
        sys.exit(
            "[content_generator] OPENAI_API_KEY not set in .env\n"
            "Get a key at https://platform.openai.com/api-keys"
        )

    client      = OpenAI(api_key=OPENAI_API_KEY)
    topics      = load_topics()
    curiosities = load_curiosities()
    existing    = {c["id"] for c in curiosities}
    new_entries = []

    import topic_guard
    tried: set = set()
    discovered = False

    for i in range(count):
        chosen = None
        for _ in range(6):   # a few tries to find a topic that is really new
            cand = topic if topic else pick_topic(topics, curiosities + new_entries, tried)
            if cand is None and not topic and not discovered:
                print(f"\n[{i+1}/{count}] Topic list exhausted — asking AI to discover new ones...")
                discover_topics(client, curiosities + new_entries, count=20)
                discovered = True
                topics = load_topics()
                cand = pick_topic(topics, curiosities + new_entries, tried)
            if cand is None:
                break
            tried.add(cand)
            dup, reason = topic_guard.check({"title": cand}, known_items(curiosities + new_entries), client)
            if dup and not topic:
                print(f"  [SKIP topic] {cand} — {reason}")
                continue
            chosen = cand
            break
        if chosen is None:
            print(f"  [SKIP] Could not find a new topic")
            continue
        print(f"\n[{i+1}/{count}] Topic: {chosen}")

        for attempt in range(3):
            try:
                # Step 1: GPT writes text
                gpt_data = gpt_generate(chosen, client)

                entry_id   = make_id(gpt_data["title"], existing | {e["id"] for e in new_entries})
                image_name = f"{entry_id}.jpg"
                image_path = IMAGES_DIR / image_name

                # Step 2: Generate image now only when called standalone.
                # When called from the auto-poster workflow, skip the image
                # here — resolve_background() generates it at post time,
                # avoiding paying twice for the same picture.
                if not os.getenv("SKIP_BATCH_IMAGES", "").lower() in ("1", "true", "yes"):
                    dalle_generate(gpt_data["image_prompt"], image_path, client)

                # Build entry
                entry = {
                    "id":           entry_id,
                    "topic":        chosen,
                    "title":        gpt_data["title"],
                    "image_text":   gpt_data["image_text"],
                    "caption":      gpt_data["caption"],
                    "image_prompt": gpt_data["image_prompt"],
                    "image_file":   image_name,
                    "posted":       False,
                }
                new_entries.append(entry)
                print(f"  [OK] {entry['title']} — image: {image_name}")
                break

            except Exception as exc:
                print(f"  [Attempt {attempt+1}/3 failed] {exc}")
                if attempt < 2:
                    time.sleep(3)
        else:
            print(f"  [SKIP] Could not generate for topic: {chosen}")

        # Pause between generations to respect rate limits
        if i < count - 1:
            time.sleep(2)

    if new_entries:
        curiosities.extend(new_entries)
        save_curiosities(curiosities)
        n = len(new_entries)
        print(f"\n[content_generator] Added {n} new entr{'y' if n==1 else 'ies'} to curiosities.json")

    return new_entries


# ── Entry point ───────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="AI content + image generator for Stiai Ca?")
    parser.add_argument("--count",       type=int, default=1,    help="How many to generate")
    parser.add_argument("--topic",       type=str, default=None, help="Specific topic")
    parser.add_argument("--list-topics", action="store_true",    help="Print all topics and exit")
    args = parser.parse_args()

    if args.list_topics:
        for t in load_topics():
            print(f"  - {t}")
        return

    generate_curiosities(count=args.count, topic=args.topic)


if __name__ == "__main__":
    main()
