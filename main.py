"""
main.py
Orchestrator for the Știai Că? Facebook auto-poster.

Workflow:
  1. Sleep a random delay (0 … MAX_RANDOM_DELAY_SECONDS) so posts never land
     at the exact same minute when the cron fires.
  2. If the unposted queue is below LOW_CONTENT_THRESHOLD, auto-generate new
     curiosities via content_generator (requires OPENAI_API_KEY).
  3. Pick the next unpublished curiosity from curiosities.json.
  4. Obtain a background image (local file → Unsplash download → error).
  5. Generate the styled post image with image_generator.
  6. Post to Facebook with facebook_poster.
  7. Mark the curiosity as posted; persist state.

Usage:
  python main.py              # normal run (with random delay)
  python main.py --no-delay   # skip the random delay (useful for testing)
  python main.py --dry-run    # generate image but do NOT post to Facebook
  python main.py --verify     # only verify Facebook credentials, then exit
"""

import argparse
import json
import os
import random
import re
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

os.environ.setdefault("PYTHONUTF8", "1")
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from dotenv import load_dotenv

load_dotenv()

import facebook_poster
import image_generator

# ── Paths ────────────────────────────────────────────────────────────────────
BASE_DIR         = Path(__file__).parent
CURIOSITIES_FILE = BASE_DIR / "content" / "curiosities.json"
LOCK_FILE        = BASE_DIR / "content" / "posting_lock.json"
IMAGES_DIR       = BASE_DIR / "assets" / "images"
OUTPUT_DIR       = BASE_DIR / "output"
POSTED_LOG       = BASE_DIR / "posted" / "posted_log.json"

# ── Env vars ─────────────────────────────────────────────────────────────────
PAGE_ID       = os.getenv("FACEBOOK_PAGE_ID", "")
ACCESS_TOKEN  = os.getenv("FACEBOOK_PAGE_ACCESS_TOKEN", "")
UNSPLASH_KEY  = os.getenv("UNSPLASH_ACCESS_KEY", "")
OPENAI_KEY    = os.getenv("OPENAI_API_KEY", "")
FORCE_REGENERATE_IMAGE = os.getenv("FORCE_REGENERATE_IMAGE", "").lower() in ("1", "true", "yes")
MAX_DELAY     = int(os.getenv("MAX_RANDOM_DELAY_SECONDS", "3600"))

# Auto-generate new content when fewer than this many unposted entries remain
LOW_CONTENT_THRESHOLD = int(os.getenv("LOW_CONTENT_THRESHOLD", "3"))
# How many new curiosities to generate when the queue is low
GENERATE_BATCH_SIZE   = int(os.getenv("GENERATE_BATCH_SIZE", "5"))
MAX_POSTS_PER_DAY     = int(os.getenv("MAX_POSTS_PER_DAY", "0"))  # 0 = unlimited
TIMEZONE              = os.getenv("TIMEZONE", "Europe/Bucharest")
LOCK_MAX_HOURS        = 6  # Skip locked topics — previous run likely posted but failed to save state


# ── State helpers ─────────────────────────────────────────────────────────────

def load_curiosities() -> list[dict]:
    with open(CURIOSITIES_FILE, encoding="utf-8") as fh:
        return json.load(fh)


def save_curiosities(data: list[dict]) -> None:
    with open(CURIOSITIES_FILE, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)


def append_posted_log(entry: dict) -> None:
    POSTED_LOG.parent.mkdir(parents=True, exist_ok=True)
    log = []
    if POSTED_LOG.exists():
        with open(POSTED_LOG, encoding="utf-8") as fh:
            log = json.load(fh)
    log.append(entry)
    with open(POSTED_LOG, "w", encoding="utf-8") as fh:
        json.dump(log, fh, ensure_ascii=False, indent=2)


def load_posted_ids() -> set[str]:
    if not POSTED_LOG.exists():
        return set()
    with open(POSTED_LOG, encoding="utf-8") as fh:
        return {e["id"] for e in json.load(fh) if e.get("id")}


def load_lock() -> dict | None:
    if not LOCK_FILE.exists():
        return None
    try:
        with open(LOCK_FILE, encoding="utf-8") as fh:
            return json.load(fh)
    except json.JSONDecodeError:
        return None


def write_lock(item_id: str) -> None:
    LOCK_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(LOCK_FILE, "w", encoding="utf-8") as fh:
        json.dump({"id": item_id, "at": datetime.now().isoformat()}, fh, indent=2)


def clear_lock() -> None:
    if LOCK_FILE.exists():
        LOCK_FILE.unlink()


def lock_should_skip(item_id: str) -> bool:
    """Skip topics claimed by a recent lock — avoids duplicate FB posts when git push failed."""
    lock = load_lock()
    if not lock or lock.get("id") != item_id:
        return False
    try:
        at = datetime.fromisoformat(lock["at"])
    except ValueError:
        return True
    age_hours = (datetime.now() - at).total_seconds() / 3600
    return age_hours < LOCK_MAX_HOURS


def sync_posted_from_log(curiosities: list[dict]) -> None:
    posted_ids = load_posted_ids()
    changed = False
    for c in curiosities:
        if c["id"] in posted_ids and not c.get("posted"):
            c["posted"] = True
            changed = True
    if changed:
        save_curiosities(curiosities)
        print(f"[main] Synced posted flags from log ({len(posted_ids)} posted total)")


def find_by_id(curiosities: list[dict], item_id: str) -> dict | None:
    for c in curiosities:
        if c["id"] == item_id:
            return c
    return None


def posts_today() -> int:
    """Count how many posts were made today (in TIMEZONE)."""
    if not POSTED_LOG.exists():
        return 0
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(TIMEZONE)
    except Exception:
        tz = None

    today = datetime.now(tz).date() if tz else datetime.now().date()
    with open(POSTED_LOG, encoding="utf-8") as fh:
        log = json.load(fh)

    count = 0
    for entry in log:
        posted_at = entry.get("posted_at", "")
        if not posted_at:
            continue
        try:
            dt = datetime.fromisoformat(posted_at)
            if tz and dt.tzinfo is None:
                dt = dt.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
            elif tz:
                dt = dt.astimezone(tz)
            if dt.date() == today:
                count += 1
        except ValueError:
            continue
    return count


# ── Duplicate protection (see topic_guard.py) ─────────────────────────────────

import topic_guard
from topic_guard import topic_stems, is_zombie_host_story as _is_zombie_host_story

MAX_DUP_CHECKS = int(os.getenv("MAX_DUP_CHECKS", "60"))  # GPT checks per run, bounds cost


def load_posted_log() -> list[dict]:
    if not POSTED_LOG.exists():
        return []
    with open(POSTED_LOG, encoding="utf-8") as fh:
        return json.load(fh)


def is_available(c: dict, posted_ids: set[str]) -> bool:
    """Candidate = not really posted (per posted_log) and not skipped as a duplicate."""
    return c["id"] not in posted_ids and not c.get("skipped")


def available_unposted_count(curiosities: list[dict]) -> int:
    """Cheap count (word check only) of queue items that look new."""
    log = load_posted_log()
    posted_ids = {e["id"] for e in log if e.get("id")}
    history = topic_guard.build_history(curiosities, log)
    return sum(
        1 for c in curiosities
        if is_available(c, posted_ids) and not topic_guard.lexical_match(c, history)
    )


def pick_next(curiosities: list[dict]) -> dict | None:
    """
    Return the next queue item that is not a repeat of anything already posted.
    Repeats are marked `skipped` (NOT `posted`), so they never pollute the
    "already posted" set — only posted_log.json defines that.
    """
    log = load_posted_log()
    posted_ids = {e["id"] for e in log if e.get("id")}
    history = topic_guard.build_history(curiosities, log)
    client = topic_guard.make_client()
    gpt_checks = 0

    for c in curiosities:
        if not is_available(c, posted_ids):
            continue
        if lock_should_skip(c["id"]):
            print(f"[main] Skipping [{c['id']}] — lock active (previous run may have posted it)")
            continue
        use_gpt = client if gpt_checks < MAX_DUP_CHECKS else None
        if use_gpt is None and client is not None:
            print(f"[main] Reached {MAX_DUP_CHECKS} GPT checks this run — stopping search.")
            return None
        dup, reason = topic_guard.check(c, history, use_gpt)
        if use_gpt is not None and not reason.startswith("similar to"):
            gpt_checks += 1
        if dup:
            print(f"[main] Skipping [{c['id']}] {c['title']} — {reason}")
            c["skipped"] = reason
            continue
        return c
    return None


def claim_next() -> None:
    """Reserve the next topic on GitHub before posting — prevents duplicate FB posts."""
    if MAX_POSTS_PER_DAY > 0:
        today_count = posts_today()
        if today_count >= MAX_POSTS_PER_DAY:
            print(
                f"[main] Daily limit reached ({today_count}/{MAX_POSTS_PER_DAY}). "
                "Not claiming a slot."
            )
            return
    curiosities = load_curiosities()
    sync_posted_from_log(curiosities)
    curiosities = load_curiosities()
    item = pick_next(curiosities)
    save_curiosities(curiosities)
    if item is None:
        print("[main] Nothing to claim — no new (non-duplicate) topic in the queue.")
        return
    write_lock(item["id"])
    print(f"[main] Claimed: [{item['id']}] {item['title']}")


def maybe_refill_queue(curiosities: list[dict]) -> list[dict]:
    """
    If fewer than LOW_CONTENT_THRESHOLD unposted entries remain and
    OPENAI_API_KEY is set, auto-generate GENERATE_BATCH_SIZE new curiosities.
    Returns the (potentially updated) curiosities list.
    """
    unposted_count = available_unposted_count(curiosities)
    if unposted_count >= LOW_CONTENT_THRESHOLD:
        return curiosities

    if not OPENAI_KEY:
        print(
            f"[main] Queue low ({unposted_count} remaining). "
            "Set OPENAI_API_KEY in .env to enable auto-generation."
        )
        return curiosities

    print(
        f"[main] Queue low ({unposted_count} remaining). "
        f"Auto-generating {GENERATE_BATCH_SIZE} new curiosities (GPT text + DALL-E image)..."
    )
    try:
        import content_generator
        content_generator.generate_curiosities(count=GENERATE_BATCH_SIZE)
        return load_curiosities()
    except Exception as exc:
        print(f"[main] Auto-generation failed: {exc}")
        return curiosities


def ensure_image_text(item: dict, curiosities: list[dict]) -> None:
    """Rewrite on-image text into one short, grammatically correct headline."""
    if not OPENAI_KEY:
        return
    try:
        import content_generator
        current = item.get("image_text", "")
        from openai import OpenAI
        client = OpenAI(api_key=OPENAI_KEY)
        polished = content_generator.rewrite_image_text(
            item["title"], current, client
        )
        if polished and polished != current:
            item["image_text"] = polished
            save_curiosities(curiosities)
            print(f"[main] Rewrote image_text for: {item['title']}")
        else:
            item["image_text"] = content_generator.clamp_image_text(current)
    except Exception as exc:
        print(f"[main] Could not rewrite image_text: {exc}")
        import content_generator
        item["image_text"] = content_generator.clamp_image_text(item.get("image_text", ""))


# ── Facebook duplicate check ──────────────────────────────────────────────────

def _already_on_facebook(item: dict) -> bool:
    """Check if a similar post was recently published on the Facebook page."""
    if not PAGE_ID or not ACCESS_TOKEN:
        return False
    try:
        import requests
        resp = requests.get(
            f"https://graph.facebook.com/v20.0/{PAGE_ID}/posts",
            params={"access_token": ACCESS_TOKEN, "fields": "message", "limit": 100},
            timeout=15,
        )
        if not resp.ok:
            return False
        title_lower = (item.get("title") or "").lower().strip()
        for post in resp.json().get("data", []):
            msg = post.get("message") or ""
            if title_lower and title_lower in msg.lower():
                return True
            fb_item = {"title": "", "image_text": msg[:250], "text": msg[:180]}
            if topic_guard.lexical_match(item, [fb_item]):
                return True
        return False
    except Exception as exc:
        print(f"[main] Facebook duplicate check failed: {exc}")
        return False


# ── Background image resolution ──────────────────────────────────────────────

def _generate_background_with_openai(curiosity: dict, force: bool = False) -> str | None:
    """Generate and save a background image when missing locally."""
    if not OPENAI_KEY:
        return None
    title = curiosity.get("title", "nature")
    prompt = curiosity.get("image_prompt") or (
        f"A visually striking photograph of {title} in its natural environment. "
        f"{curiosity.get('image_keywords', '')}. "
        "Show an interesting angle or action — NOT a centered close-up staring at camera. "
        "Subject in the upper 60% of frame, lower 40% darker/blurred for text overlay. "
        "Cinematic lighting, professional photography, 4:5 portrait, no text, no watermark."
    )
    # Ensure the subject is explicit even when image_prompt exists
    if title.lower() not in prompt.lower():
        prompt = f"Main subject: {title}. {prompt}"

    image_name = curiosity.get("image_file") or f"{curiosity['id']}.jpg"
    save_path = IMAGES_DIR / image_name
    if save_path.exists() and not force:
        return str(save_path)
    if save_path.exists() and force:
        save_path.unlink()
        print(f"[main] Regenerating image (force): {image_name}")
    else:
        print(f"[main] Generating image via OpenAI: {image_name}")
    try:
        from openai import OpenAI
        import content_generator
        client = OpenAI(api_key=OPENAI_KEY)
        return content_generator.dalle_generate(prompt, save_path, client)
    except Exception as exc:
        print(f"[main] OpenAI image generation failed: {exc}")
        return None


def resolve_background(curiosity: dict) -> str:
    """
    Returns a local path to a background image for *curiosity*.
    Always prefers a topic-matched AI image. Never uses random unrelated photos.
    """
    force = FORCE_REGENERATE_IMAGE

    # 1. Regenerate fresh image when forced (cloud default) or when file missing
    if force or not (curiosity.get("image_file") and (IMAGES_DIR / curiosity["image_file"]).exists()):
        generated = _generate_background_with_openai(curiosity, force=force)
        if generated:
            return generated

    # 2. Use existing local file if present and not forcing
    if curiosity.get("image_file"):
        local = IMAGES_DIR / curiosity["image_file"]
        if local.exists():
            return str(local)
        print(f"[main] image_file '{curiosity['image_file']}' not found — generating...")
        generated = _generate_background_with_openai(curiosity, force=True)
        if generated:
            return generated

    # 3. Unsplash fallback (keyword-matched)
    cache_name = f"bg_{curiosity['id']}.jpg"
    cache_path = IMAGES_DIR / cache_name
    if cache_path.exists() and not force:
        return str(cache_path)

    if UNSPLASH_KEY and curiosity.get("image_keywords"):
        print(f"[main] Downloading background from Unsplash: {curiosity['image_keywords']}")
        try:
            return image_generator.download_background(
                keywords=curiosity["image_keywords"],
                unsplash_key=UNSPLASH_KEY,
                save_path=str(cache_path),
            )
        except Exception as exc:
            print(f"[main] Unsplash download failed: {exc}")

    # 4. Last resort: generate with OpenAI
    generated = _generate_background_with_openai(curiosity, force=True)
    if generated:
        return generated

    raise FileNotFoundError(
        f"No background image for '{curiosity.get('title')}'. "
        "Set OPENAI_API_KEY to auto-generate matching images."
    )


# ── Main flow ─────────────────────────────────────────────────────────────────

def run(dry_run: bool = False) -> None:
    if not PAGE_ID or not ACCESS_TOKEN:
        sys.exit(
            "[main] ERROR: FACEBOOK_PAGE_ID and FACEBOOK_PAGE_ACCESS_TOKEN must be set in .env"
        )

    if MAX_POSTS_PER_DAY > 0 and not dry_run:
        today_count = posts_today()
        if today_count >= MAX_POSTS_PER_DAY:
            print(
                f"[main] Daily limit reached ({today_count}/{MAX_POSTS_PER_DAY}). "
                "Skipping — will try again at next cron trigger."
            )
            return

    curiosities = load_curiosities()
    sync_posted_from_log(curiosities)
    curiosities = load_curiosities()

    # Refill queue with AI-generated content when running low
    curiosities = maybe_refill_queue(curiosities)
    posted_ids = load_posted_ids()

    # Use the topic claimed by the --claim step (already duplicate-checked there)
    item = None
    lock = load_lock()
    if lock and lock.get("id"):
        item = find_by_id(curiosities, lock["id"])
        if item and is_available(item, posted_ids):
            print(f"[main] Using claimed: [{item['id']}] {item['title']}")
        else:
            item = None

    for _ in range(3):
        if item is None:
            item = pick_next(curiosities)
            save_curiosities(curiosities)
        if item is None and OPENAI_KEY:
            print("[main] No new topic in the queue — generating fresh content...")
            try:
                import content_generator
                content_generator.generate_curiosities(count=GENERATE_BATCH_SIZE)
                curiosities = load_curiosities()
                item = pick_next(curiosities)
                save_curiosities(curiosities)
            except Exception as exc:
                print(f"[main] Auto-generation failed: {exc}")
        if item is None:
            print("[main] No new (non-duplicate) content available. Nothing posted.")
            return

        # Last safety net: is it already among the page's recent Facebook posts?
        if not dry_run and _already_on_facebook(item):
            print(f"[main] Skipping — '{item['title']}' is already on the page")
            item["skipped"] = "already on Facebook"
            save_curiosities(curiosities)
            item = None
            continue
        break
    else:
        print("[main] Could not find a postable topic after 3 tries.")
        return

    write_lock(item["id"])
    print(f"[main] Selected: [{item['id']}] {item['title']}")

    ensure_image_text(item, curiosities)

    # Resolve background image
    bg_path = resolve_background(item)
    print(f"[main] Background: {bg_path}")

    # Generate post image
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    ts        = datetime.now().strftime("%Y%m%d_%H%M%S")
    img_name  = f"{item['id']}_{ts}.jpg"
    img_path  = str(OUTPUT_DIR / img_name)

    image_generator.generate_post_image(
        background_path=bg_path,
        title=item["image_text"],
        image_text=item["title"],
        output_path=img_path,
    )

    if dry_run:
        print(f"[main] DRY RUN — image saved to {img_path} but NOT posted to Facebook.")
        return

    # Post to Facebook
    result = facebook_poster.post_photo_to_page(
        page_id=PAGE_ID,
        access_token=ACCESS_TOKEN,
        image_path=img_path,
        caption=item["caption"],
    )

    # Mark as posted
    item["posted"] = True
    save_curiosities(curiosities)
    append_posted_log({
        "id":          item["id"],
        "title":       item["title"],
        "posted_at":   datetime.now().isoformat(),
        "fb_post_id":  result.get("post_id") or result.get("id"),
        "image_file":  img_name,
        "subject":     item.get("subject", ""),
    })
    clear_lock()
    print(f"[main] Done ✓  ({item['title']})")


# ── Entry point ───────────────────────────────────────────────────────────────

def main() -> None:
    parser = argparse.ArgumentParser(description="Știai Că? Facebook auto-poster")
    parser.add_argument("--no-delay",  action="store_true", help="Skip random pre-post delay")
    parser.add_argument("--dry-run",   action="store_true", help="Generate image only, do not post")
    parser.add_argument("--verify",    action="store_true", help="Verify Facebook credentials and exit")
    parser.add_argument("--claim",     action="store_true", help="Claim next topic (write lock file, do not post)")
    args = parser.parse_args()

    if args.verify:
        ok = facebook_poster.verify_credentials(PAGE_ID, ACCESS_TOKEN)
        sys.exit(0 if ok else 1)

    if args.claim:
        claim_next()
        return

    if not args.no_delay and MAX_DELAY > 0:
        delay = random.randint(0, MAX_DELAY)
        wake  = datetime.now().strftime("%H:%M:%S")
        print(f"[main] Random delay: sleeping {delay}s (started at {wake})")
        time.sleep(delay)

    run(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
