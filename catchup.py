"""
Catchup script - grabs recent Slack history and fills in any gaps.
Safe to run anytime, deduplicates by slack_ts.
Stops early if it hits 20 consecutive already-seen entries.

Usage:
  python3 catchup.py              # default: last 24 hours
  python3 catchup.py 1h           # last 1 hour
  python3 catchup.py 6h           # last 6 hours
  python3 catchup.py 12h          # last 12 hours
  python3 catchup.py 24h          # last 24 hours
  python3 catchup.py 3d           # last 3 days
  python3 catchup.py 7d           # last 7 days
  python3 catchup.py 30d          # last 30 days
  python3 catchup.py all          # entire channel history (paginated)
"""
import os
import re
import sys
import sqlite3
import time
import logging
import urllib.request
import json
from datetime import datetime, timezone

logging.basicConfig(level=logging.INFO)

DB_FILE = "/data/stats.db"
TOKEN = os.environ["SLACK_BOT_TOKEN"]
_raw = os.environ.get("SLACK_CHANNEL_IDS", os.environ.get("SLACK_CHANNEL_ID", ""))
CHANNELS = [c.strip() for c in _raw.split(",") if c.strip()]

DUPE_STOP = 20  # stop after this many consecutive already-seen entries

RCC_USER = r'\*?[\w][\w\s]*\*?\s*\(_?(\w+rcc)_?\)'
TICKET_LINK_RE = re.compile(r'<(https?://[^|>]+)\|(INC\d+|SCTASK\d+|RITM\d+|REQ\d+|CHG\d+|PRB\d+)>')
TICKET_BARE_RE = re.compile(r'(INC\d+|SCTASK\d+|RITM\d+|REQ\d+|CHG\d+|PRB\d+)')
PATTERNS = [
    ("public_comment", re.compile(r'Public comment added by\s+' + RCC_USER)),
    ("work_note",      re.compile(r'Work note added by\s+' + RCC_USER)),
    ("state_change",   re.compile(r'state changed to\s+.+?\s+by\s+' + RCC_USER)),
    ("assignment",     re.compile(r'assigned to\s+.+?\s+by\s+' + RCC_USER)),
]


def parse_window(arg):
    """parse time window arg, returns oldest timestamp or None for all"""
    if arg == "all":
        return None
    arg = arg.lower().strip()
    now = time.time()
    if arg.endswith("h"):
        return str(now - int(arg[:-1]) * 3600)
    elif arg.endswith("d"):
        return str(now - int(arg[:-1]) * 86400)
    else:
        # default 24h
        return str(now - 86400)


def get_db():
    db = sqlite3.connect(DB_FILE)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=5000")
    return db


def fetch_page(channel, oldest=None, cursor=None):
    url = f"https://slack.com/api/conversations.history?channel={channel}&limit=200"
    if oldest:
        url += f"&oldest={oldest}"
    if cursor:
        url += f"&cursor={cursor}"
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + TOKEN})
    data = json.loads(urllib.request.urlopen(req).read())
    if not data.get("ok"):
        logging.error(f"slack error for {channel}: {data.get('error')}")
        return [], None
    msgs = data.get("messages", [])
    next_cursor = data.get("response_metadata", {}).get("next_cursor")
    return msgs, next_cursor


def extract_ticket(text):
    m = TICKET_LINK_RE.search(text)
    if m:
        return m.group(2), m.group(1)
    m = TICKET_BARE_RE.search(text)
    if m:
        return m.group(1), None
    return None, None


def main():
    window = sys.argv[1] if len(sys.argv) > 1 else "24h"
    oldest = parse_window(window)
    logging.info(f"catchup window: {window}" + (f" (oldest={oldest})" if oldest else " (all history)"))

    db = get_db()

    # load existing slack_ts for dedup
    existing = set()
    for row in db.execute("SELECT slack_ts FROM history WHERE slack_ts IS NOT NULL"):
        existing.add(row[0])
    logging.info(f"{len(existing)} existing slack_ts values loaded")

    added = 0

    for ch in CHANNELS:
        logging.info(f"fetching from {ch}")
        consecutive_dupes = 0
        cursor = None
        pages = 0
        ch_added = 0
        stopped_early = False

        while True:
            msgs, cursor = fetch_page(ch, oldest, cursor)
            pages += 1

            batch = []
            for m in msgs:
                text = m.get("text", "")
                slack_ts = m.get("ts", "")

                if "Checklist item added:" in text:
                    continue

                # check if this is a ticket update at all
                matched = False
                for utype, pat in PATTERNS:
                    match = pat.search(text)
                    if match:
                        matched = True
                        if slack_ts in existing:
                            consecutive_dupes += 1
                            if consecutive_dupes >= DUPE_STOP:
                                logging.info(f"  [{ch}] hit {DUPE_STOP} consecutive dupes, stopping early")
                                stopped_early = True
                                break
                        else:
                            consecutive_dupes = 0
                            username = match.group(1)
                            if utype == "work_note" and "Checklist item checked off:" in text:
                                utype = "checklist"

                            ts = datetime.fromtimestamp(float(slack_ts), tz=timezone.utc).isoformat()
                            ticket_id, ticket_url = extract_ticket(text)

                            batch.append((username, utype, ts, ch, ticket_id, ticket_url, slack_ts))
                            existing.add(slack_ts)
                            ch_added += 1
                        break

                if stopped_early:
                    break

            if batch:
                db.executemany(
                    "INSERT INTO history (username, type, timestamp, channel, ticket, ticket_url, slack_ts) VALUES (?,?,?,?,?,?,?)",
                    batch
                )
                db.commit()

            logging.info(f"  [{ch}] page {pages}: +{len(batch)} new, {ch_added} total from channel")

            if stopped_early or not cursor:
                break
            time.sleep(1)

        added += ch_added
        logging.info(f"  [{ch}] done: {ch_added} added across {pages} pages" + (" (stopped early)" if stopped_early else ""))

    total = db.execute("SELECT COUNT(*) FROM history").fetchone()[0]
    logging.info(f"catchup done: added {added}, {total} total rows in db")
    db.close()


if __name__ == "__main__":
    main()
