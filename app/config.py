import yaml
import sys
import logging
from pathlib import Path

CONFIG_PATH = "/config/config.yml"
logger = logging.getLogger(__name__)


def load_config(path: str = CONFIG_PATH, exit_on_error: bool = True) -> dict | None:
    """
    Loads and validates config.yml.

    exit_on_error=True (startup): fail fast with a clear message, as before.
    exit_on_error=False (hot-reload from the check loop / web UI): a bad edit
    to config.yml must not take down the whole process, so this logs the
    problem and returns None instead, letting the caller keep running with
    the last known-good config.
    """
    config_path = Path(path)
    if not config_path.exists():
        _report_error(f"Configuration file not found: {path}", exit_on_error)
        return None

    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    errors = validate_config(config)
    if errors:
        _report_error("Configuration errors:\n" + "\n".join(f"  - {e}" for e in errors), exit_on_error)
        return None

    return config


def _report_error(message: str, exit_on_error: bool):
    if exit_on_error:
        print(f"[ERROR] {message}")
        sys.exit(1)
    logger.error(message)


def save_config(config: dict, path: str = CONFIG_PATH):
    config_path = Path(path)
    with open(config_path, "w", encoding="utf-8") as f:
        yaml.safe_dump(config, f, sort_keys=False, allow_unicode=True)


def validate_config(config: dict) -> list[str]:
    errors = []

    if not config.get("games"):
        errors.append("No games configured under 'games'")

    notif = config.get("notifications", {})
    email = notif.get("email", {})
    if email.get("enabled"):
        for field in ["smtp_host", "smtp_port", "smtp_user", "smtp_password", "from_address", "to_addresses"]:
            if not email.get(field):
                errors.append(f"notifications.email.{field} is missing")

    return errors
