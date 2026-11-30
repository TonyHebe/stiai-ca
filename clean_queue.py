"""
clean_queue.py — one-time repair of content/curiosities.json (safe to re-run).

  1. `posted` = True only for items that are really in posted/posted_log.json
     (the old bug flagged thousands of never-posted items as posted).
  2. Queue items that repeat a posted topic, or an earlier queue item, are removed
     (word check only; the GPT check still runs at posting time).
  3. Posted items are kept (their captions feed the duplicate checker).

Usage:
  python clean_queue.py            # show what would change
  python clean_queue.py --apply    # write the cleaned file
  python clean_queue.py --apply --gpt   # also let GPT remove reworded repeats
                                        # (needs OPENAI_API_KEY in .env, ~$0.50-1 once)
"""

import argparse
import json
from pathlib import Path

import topic_guard

BASE = Path(__file__).parent
CUR  = BASE / "content" / "curiosities.json"
LOG  = BASE / "posted" / "posted_log.json"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--gpt", action="store_true", help="semantic pass with the GPT judge")
    args = ap.parse_args()

    cur = json.loads(CUR.read_text(encoding="utf-8"))
    log = json.loads(LOG.read_text(encoding="utf-8")) if LOG.exists() else []
    posted_ids = {e["id"] for e in log if e.get("id")}

    client = None
    if args.gpt:
        from dotenv import load_dotenv
        load_dotenv()
        client = topic_guard.make_client()
        if client is None:
            raise SystemExit("--gpt needs OPENAI_API_KEY in .env and the openai package")

    history = topic_guard.build_history(cur, log)
    kept, removed = [], []
    for c in cur:
        c.pop("skipped", None)
        if c["id"] in posted_ids:
            c["posted"] = True
            kept.append(c)
            continue
        c["posted"] = False
        hit = topic_guard.lexical_match(c, history)
        if hit:
            removed.append((c["title"], hit["title"]))
            continue
        if client is not None:
            dup, reason = topic_guard.check(c, history, client)
            print(f"   GPT: {c['title']} -> {'REPEAT ' + reason if dup else 'new'}")
            if dup:
                removed.append((c["title"], reason))
                continue
        kept.append(c)
        history.append({  # later queue items must not repeat this one either
            "id": c["id"], "title": c.get("title", ""), "subject": c.get("subject", ""),
            "image_text": c.get("image_text", ""), "text": topic_guard.snippet(c.get("caption", "")),
        })

    queue = [c for c in kept if not c["posted"]]
    print(f"Entries before: {len(cur)}")
    print(f"Really posted:  {len(kept) - len(queue)}")
    print(f"Queue (new):    {len(queue)}")
    print(f"Removed repeats:{len(removed)}")
    for t, h in removed[:15]:
        print(f"   - {t}  ~  {h}")
    if args.apply:
        CUR.write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Written.")
    else:
        print("Dry run — add --apply to write.")


if __name__ == "__main__":
    main()
