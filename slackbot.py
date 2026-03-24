import os
import re
import sqlite3
import logging
from datetime import datetime, timezone
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

logging.basicConfig(level=logging.INFO)

app = App(token=os.environ["SLACK_BOT_TOKEN"])

DB_FILE = "/data/stats.db"

_raw = os.environ.get("SLACK_CHANNEL_IDS", os.environ.get("SLACK_CHANNEL_ID", ""))
CHANNEL_IDS = set(c.strip() for c in _raw.split(",") if c.strip())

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


def get_db():
    db = sqlite3.connect(DB_FILE)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=5000")
    return db


def init_db():
    db = get_db()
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
    db.close()
    logging.info("db initialized")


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


def process_text(text, channel, slack_ts=None):
    result = detect_type_and_user(text)
    if not result:
        return

    update_type, username = result
    ticket_id, ticket_url = extract_ticket(text)

    ts = datetime.now(timezone.utc).isoformat()

    db = get_db()
    db.execute(
        "INSERT INTO history (username, type, timestamp, channel, ticket, ticket_url, slack_ts) VALUES (?,?,?,?,?,?,?)",
        (username, update_type, ts, channel, ticket_id, ticket_url, slack_ts)
    )
    db.commit()
    db.close()

    logging.info(f"logged {update_type} for {username} ticket={ticket_id}")


@app.event("message")
def handle_message(event, logger):
    channel = event.get("channel", "")
    if CHANNEL_IDS and channel not in CHANNEL_IDS:
        return
    if event.get("subtype") in ("channel_join", "channel_leave"):
        return

    if event.get("subtype") == "message_changed":
        text = event.get("message", {}).get("text", "")
    else:
        text = event.get("text", "")

    slack_ts = event.get("ts")
    process_text(text, channel, slack_ts)


if __name__ == "__main__":
    init_db()
    handler = SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])
    handler.start()
