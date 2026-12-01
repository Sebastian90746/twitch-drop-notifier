import threading
from datetime import datetime, timezone

_lock = threading.Lock()
_status = {
    "started_at": None,
    "test_mode": False,
    "check_interval_minutes": None,
    "monitored_games": [],
    "last_check_at": None,
    "last_success_at": None,
    "next_check_at": None,
    "last_all_active_count": None,
    "last_monitored_count": None,
    "last_new_count": None,
    "last_notification_at": None,
    "last_error": None,
    "config_errors": [],
}


def update(**kwargs):
    with _lock:
        _status.update(kwargs)


def get() -> dict:
    with _lock:
        return dict(_status)


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()
