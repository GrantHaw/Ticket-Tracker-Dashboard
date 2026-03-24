import os
import re
import sqlite3
import time
import logging
from datetime import datetime, timezone
from slack_sdk import WebClient

logging.basicConfig(level=logging.INFO)

DB_FILE = "/data/stats.db"
BOT_TOKEN = os.environ["SLACK_BOT_TOKEN"]
_raw = os.environ.get("SLACK_CHANNEL_IDS", "")
CHANNEL_IDS = [c.strip() for c in _raw.split(",") if c.strip()]

RCC_USER = r'\*?[\w][\w\s]*\*?\s*\(_?(\w+rcc)_?\)'

TICKET_LINK_RE = re.compile(r'<(https?://[^|>]+)\|(INC\d+|SCTASK\d+|RITM\d+|REQ\d+|CHG\d+|PRB\d+)>')
TICKET_BARE_RE = re.compile(r'(INC\d+|SCTASK\d+|RITM\d+|REQ\d+|CHG\d+|PRB\d+)')

PATTERNS = [
    ("public_comment", re.compile(r'Public comment added by\s+' + RCC_USER)),
    ("work_note",      re.compile(r'Work note added by\s+' + RCC_USER)),
    ("state_change",   re.compile(r'state changed to\s+.+?\s+by\s+' + RCC_USER)),
    ("assignment",     re.compile(r'assigned to\s+.+?\s+by\s+' + RCC_USER)),
]

SKIP_PHRASES = ["Checklist item added:"]

client = WebClient(token=BOT_TOKEN)


def get_db():
    db = sqlite3.connect(DB_FILE)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=5000")
    return db


def init_db(db):
    db.execute('''CREATE TABLE IF NOT EXISTS history (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        username TEXT NOT NULL,
        type TEXT NOT NULL,
        timestamp TEXT NOT NULL,
        channel TEXT,
        ticket TEXT,
        ticket_url TEXT,
        slack_ts TEXT
    )''')
    db.execute('CREATE INDEX IF NOT EXISTS idx_ts ON history(timestamp)')
    db.execute('CREATE INDEX IF NOT EXISTS idx_user ON history(username)')
    db.execute('CREATE INDEX IF NOT EXISTS idx_slack_ts ON history(slack_ts)')
    db.commit()


def extract_ticket(text):
    m = TICKET_LINK_RE.search(text)
    if m:
        return m.group(2), m.group(1)
    m = TICKET_BARE_RE.search(text)
    if m:
        return m.group(1), None
    return None, None


def detect_type_and_user(text):
    for phrase in SKIP_PHRASES:
        if phrase in text:
            return None
    for update_type, pattern in PATTERNS:
        m = pattern.search(text)
        if m:
            username = m.group(1)
            if update_type == "work_note" and "Checklist item checked off:" in text:
                update_type = "checklist"
            return update_type, username
    return None


def fetch_page(channel_id, cursor=None):
    for attempt in range(5):
        try:
            kwargs = {"channel": channel_id, "limit": 200}
            if cursor:
                kwargs["cursor"] = cursor
            return client.conversations_history(**kwargs)
        except Exception as e:
            if "ratelimited" in str(e).lower():
                logging.info(f"  [{channel_id}] rate limited, waiting 60s...")
                time.sleep(60)
            else:
                logging.warning(f"  [{channel_id}] request failed (attempt {attempt+1}/5): {e}")
                time.sleep(5 * (attempt + 1))
                if attempt == 4:
                    raise
    return None


def process_page(messages, channel_id, db):
    batch = []
    for msg in messages:
        text = msg.get("text", "")
        slack_ts = msg.get("ts", "0")
        dt = datetime.fromtimestamp(float(slack_ts), tz=timezone.utc).isoformat()

        result = detect_type_and_user(text)
        if not result:
            continue

        update_type, username = result
        ticket_id, ticket_url = extract_ticket(text)

        batch.append((username, update_type, dt, channel_id, ticket_id, ticket_url, slack_ts))

    if batch:
        db.executemany(
            "INSERT INTO history (username, type, timestamp, channel, ticket, ticket_url, slack_ts) VALUES (?,?,?,?,?,?,?)",
            batch
        )
        db.commit()

    return len(batch)


def backfill_interleaved(channel_ids):
    db = get_db()
    init_db(db)

    channels = []
    for ch in channel_ids:
        channels.append({"id": ch, "cursor": None, "done": False, "pages": 0, "count": 0})

    total_pages = 0
    total_count = 0

    while any(not c["done"] for c in channels):
        for ch in channels:
            if ch["done"]:
                continue

            resp = fetch_page(ch["id"], ch["cursor"])
            if resp is None:
                ch["done"] = True
                continue

            messages = resp.get("messages", [])
            added = process_page(messages, ch["id"], db)
            ch["pages"] += 1
            ch["count"] += added
            total_pages += 1
            total_count += added

            logging.info(f"[{ch['id']}] page {ch['pages']} done, {ch['count']} from this channel, {total_count} total.")

            if resp.get("has_more"):
                ch["cursor"] = resp["response_metadata"]["next_cursor"]
            else:
                ch["done"] = True
                logging.info(f"[{ch['id']}] finished! {ch['count']} updates across {ch['pages']} pages.")

            time.sleep(1)

    row = db.execute("SELECT COUNT(*) FROM history").fetchone()
    logging.info(f"all done! {total_count} new across {total_pages} pages. {row[0]} total rows in db.")
    db.close()


if __name__ == "__main__":
    backfill_interleaved(CHANNEL_IDS)
