import sqlite3
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger(__name__)

DB_FILE = Path("/data/drops.db")
_write_lock = threading.Lock()


def _connect() -> sqlite3.Connection:
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_FILE, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db():
    with _connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS seen_campaigns (
                campaign_id TEXT PRIMARY KEY,
                first_seen_at TEXT NOT NULL
            )
        """)
        conn.execute("""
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
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_drop_log_game ON drop_log(game)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_drop_log_first_seen ON drop_log(first_seen)")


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
