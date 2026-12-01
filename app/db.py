import json
import sqlite3
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

DB_FILE = Path("/data/drops.db")
_write_lock = threading.Lock()


@contextmanager
def _connect():
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        with conn:
            yield conn
    finally:
        conn.close()


# Index + 1 is the schema version stored in PRAGMA user_version. Append only.
# The first entry uses IF NOT EXISTS because databases created before
# versioning already have these tables at version 0.
_MIGRATIONS = [
    [
        """
        CREATE TABLE IF NOT EXISTS seen_campaigns (
            campaign_id TEXT PRIMARY KEY,
            first_seen_at TEXT NOT NULL
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS drop_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            first_seen TEXT NOT NULL,
            game TEXT NOT NULL,
            game_id TEXT,
            campaign TEXT NOT NULL,
            campaign_id TEXT,
            item_name TEXT NOT NULL,
            benefit_id TEXT,
            tbd_id TEXT,
            type TEXT,
            requirement TEXT,
            campaign_start TEXT,
            campaign_end TEXT,
            UNIQUE(campaign_id, tbd_id, benefit_id)
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_drop_log_game ON drop_log(game)",
        "CREATE INDEX IF NOT EXISTS idx_drop_log_first_seen ON drop_log(first_seen)",
    ],
    [
        "CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    ],
]


def init_db():
    with _write_lock, _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > len(_MIGRATIONS):
            logger.warning(f"{DB_FILE} was created by a newer version (schema {version})")
            return
        for number, statements in enumerate(_MIGRATIONS[version:], start=version + 1):
            for statement in statements:
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {number}")
            logger.info(f"Database schema migrated to version {number}")


def ping():
    with _connect() as conn:
        conn.execute("SELECT 1 FROM settings LIMIT 1").fetchone()


def has_settings() -> bool:
    with _connect() as conn:
        return conn.execute("SELECT 1 FROM settings LIMIT 1").fetchone() is not None


def load_settings() -> dict:
    with _connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    return {row["key"]: json.loads(row["value"]) for row in rows}


def save_settings(settings: dict, only_if_empty: bool = False) -> bool:
    """Replaces all settings in one transaction. Returns False if only_if_empty prevented it."""
    with _write_lock, _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        if only_if_empty and conn.execute("SELECT 1 FROM settings LIMIT 1").fetchone():
            return False
        conn.execute("DELETE FROM settings")
        conn.executemany(
            "INSERT INTO settings (key, value) VALUES (?, ?)",
            [(key, json.dumps(value)) for key, value in settings.items()],
        )
    return True


def load_seen_ids() -> set[str]:
    with _connect() as conn:
        rows = conn.execute("SELECT campaign_id FROM seen_campaigns").fetchall()
    return {row["campaign_id"] for row in rows}


def mark_seen(campaign_ids: list[str]):
    if not campaign_ids:
        return
    now = datetime.now(timezone.utc).isoformat()
    with _write_lock, _connect() as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO seen_campaigns (campaign_id, first_seen_at) VALUES (?, ?)",
            [(cid, now) for cid in campaign_ids],
        )


def _fmt_requirement(drop: dict) -> str:
    if drop["type"] == "subscription":
        return f"sub x{drop['required_subs']}"
    elif drop["type"] == "watch":
        minutes = drop["required_minutes"]
        if minutes < 60:
            return f"{minutes} min"
        hours = minutes // 60
        remaining = minutes % 60
        return f"{hours} h {remaining} min" if remaining else f"{hours} h"
    return "event"


def log_new_drops(campaigns: list[dict]) -> int:
    """
    Inserts newly seen drops into the drop_log table.
    Unique key: campaign_id + tbd_id + benefit_id. Returns the number of new rows written.
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rows = []
    for campaign in campaigns:
        campaign_id = campaign.get("campaign_id", "")
        for drop in campaign.get("drops", []):
            rows.append((
                now,
                campaign["game"],
                campaign.get("game_id", ""),
                campaign["name"],
                campaign_id,
                drop["name"],
                drop.get("benefit_id", ""),
                drop.get("tbd_id", ""),
                drop["type"],
                _fmt_requirement(drop),
                campaign.get("start_at", ""),
                campaign.get("ends_at", ""),
            ))

    if not rows:
        return 0

    try:
        with _write_lock, _connect() as conn:
            before = conn.total_changes
            conn.executemany(
                """
                INSERT OR IGNORE INTO drop_log
                (first_seen, game, game_id, campaign, campaign_id, item_name,
                 benefit_id, tbd_id, type, requirement, campaign_start, campaign_end)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            new_rows = conn.total_changes - before
    except sqlite3.Error as e:
        logger.error(f"Failed to write drop log: {e}")
        return 0

    if new_rows:
        logger.info(f"Drop log: {new_rows} new item(s) written to {DB_FILE}")
    else:
        logger.debug("Drop log: no new items to write")

    return new_rows


def query_drop_log(game: str | None = None, drop_type: str | None = None,
                    search: str | None = None, limit: int = 100, offset: int = 0) -> list[dict]:
    query = "SELECT * FROM drop_log WHERE 1=1"
    params: list = []

    if game:
        query += " AND game = ?"
        params.append(game)
    if drop_type:
        query += " AND type = ?"
        params.append(drop_type)
    if search:
        query += " AND (item_name LIKE ? OR campaign LIKE ?)"
        like = f"%{search}%"
        params.extend([like, like])

    query += " ORDER BY id DESC LIMIT ? OFFSET ?"
    params.extend([limit, offset])

    with _connect() as conn:
        rows = conn.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def list_games_in_log() -> list[str]:
    with _connect() as conn:
        rows = conn.execute("SELECT DISTINCT game FROM drop_log ORDER BY game").fetchall()
    return [row["game"] for row in rows]
