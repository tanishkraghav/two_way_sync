# db.py
import sqlite3
import threading
from contextlib import contextmanager
import time

_lock = threading.Lock()

def init_db(path):
    with _get_conn(path) as conn:
        cur = conn.cursor()
        cur.execute("""
            CREATE TABLE IF NOT EXISTS mappings (
                github_issue_id INTEGER PRIMARY KEY,
                trello_card_id TEXT UNIQUE,
                created_at INTEGER
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS processed_events (
                provider TEXT,
                event_id TEXT,
                received_at INTEGER,
                PRIMARY KEY (provider, event_id)
            )
        """)
        conn.commit()

@contextmanager
def _get_conn(path):
    # SQLite connections aren't thread-safe by default; create per-call connection
    conn = sqlite3.connect(path, check_same_thread=False)
    try:
        yield conn
    finally:
        conn.close()

def add_mapping(path, github_issue_id, trello_card_id):
    ts = int(time.time())
    with _lock:
        with _get_conn(path) as conn:
            cur = conn.cursor()
            cur.execute("""
                INSERT OR REPLACE INTO mappings (github_issue_id, trello_card_id, created_at)
                VALUES (?, ?, ?)
            """, (github_issue_id, trello_card_id, ts))
            conn.commit()

def get_mapping_by_github(path, github_issue_id):
    with _get_conn(path) as conn:
        cur = conn.cursor()
        cur.execute("SELECT trello_card_id FROM mappings WHERE github_issue_id = ?", (github_issue_id,))
        row = cur.fetchone()
        return row[0] if row else None

def get_mapping_by_trello(path, trello_card_id):
    with _get_conn(path) as conn:
        cur = conn.cursor()
        cur.execute("SELECT github_issue_id FROM mappings WHERE trello_card_id = ?", (trello_card_id,))
        row = cur.fetchone()
        return row[0] if row else None

def mark_event_processed(path, provider, event_id):
    ts = int(time.time())
    with _lock:
        with _get_conn(path) as conn:
            cur = conn.cursor()
            cur.execute("""
                INSERT OR IGNORE INTO processed_events (provider, event_id, received_at)
                VALUES (?, ?, ?)
            """, (provider, event_id, ts))
            conn.commit()

def is_event_processed(path, provider, event_id):
    with _get_conn(path) as conn:
        cur = conn.cursor()
        cur.execute("""
            SELECT 1 FROM processed_events WHERE provider = ? AND event_id = ? LIMIT 1
        """, (provider, event_id))
        return cur.fetchone() is not None
