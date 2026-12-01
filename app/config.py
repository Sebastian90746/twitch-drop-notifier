import copy
import json
import logging
import os
from pathlib import Path

import yaml

import db

logger = logging.getLogger(__name__)

LEGACY_CONFIG_PATH = Path("/config/config.yml")

DEFAULT_CONFIG = {
    "games": [],
    "check_interval_minutes": 15,
    "test_mode": False,
    "web_ui_port": 8080,
    "drops_api_key": "",
    "notifications": {
        "email": {
            "enabled": False,
            "smtp_host": "",
            "smtp_port": 587,
            "smtp_user": "",
            "smtp_password": "",
            "from_address": "",
            "to_addresses": [],
        },
    },
}


def load_config() -> dict:
    """Returns the stored configuration, with defaults for anything not set."""
    return normalize_config(db.load_settings())


def save_config(config: dict):
    db.save_settings(normalize_config(config))


def validate_config(config: dict) -> list[str]:
    errors = []

    games = config.get("games")
    if not _is_str_list(games):
        errors.append("'games' must be a list of names")
    elif not games:
        errors.append("No games configured under 'games'")

    if not _is_int_in_range(config.get("check_interval_minutes"), 1, 10080):
        errors.append("'check_interval_minutes' must be a whole number between 1 and 10080")
    if not isinstance(config.get("test_mode", False), bool):
        errors.append("'test_mode' must be true or false")

    api_key = config.get("drops_api_key", "")
    if not isinstance(api_key, str) or not (api_key.isascii() and api_key.isprintable()):
        errors.append("'drops_api_key' contains invalid characters")

    email = config.get("notifications", {}).get("email", {})
    if not isinstance(email.get("enabled", False), bool):
        errors.append("'notifications.email.enabled' must be true or false")
    if not _is_int_in_range(email.get("smtp_port", 587), 1, 65535):
        errors.append("'notifications.email.smtp_port' must be a port number")
    if not _is_str_list(email.get("to_addresses", [])):
        errors.append("'notifications.email.to_addresses' must be a list of addresses")
    for field in ["smtp_host", "smtp_user", "smtp_password", "from_address"]:
        if not isinstance(email.get(field, ""), str):
            errors.append(f"'notifications.email.{field}' must be text")
    if email.get("enabled"):
        for field in ["smtp_host", "smtp_port", "smtp_user", "smtp_password", "from_address", "to_addresses"]:
            if not email.get(field):
                errors.append(f"notifications.email.{field} is missing")

    return errors


def normalize_config(raw: dict) -> dict:
    """
    Merges raw values over the defaults and fixes harmless type differences
    (e.g. a single game instead of a list). Unknown keys are dropped. Values
    that can't be interpreted become None, which validate_config() reports.
    """
    config = copy.deepcopy(DEFAULT_CONFIG)
    _merge_known(config, raw)
    email = config["notifications"]["email"]
    raw_notifications = raw.get("notifications")
    if isinstance(raw_notifications, dict) and isinstance(raw_notifications.get("email"), dict):
        _merge_known(email, raw_notifications["email"])

    config["games"] = _to_str_list(config["games"])
    email["to_addresses"] = _to_str_list(email["to_addresses"])
    config["check_interval_minutes"] = _to_int(config["check_interval_minutes"])
    # Not editable in the web UI, so a bad value must not block anything.
    config["web_ui_port"] = _to_int(config["web_ui_port"])
    if not _is_int_in_range(config["web_ui_port"], 1, 65535):
        config["web_ui_port"] = DEFAULT_CONFIG["web_ui_port"]
    email["smtp_port"] = _to_int(email["smtp_port"])
    config["drops_api_key"] = _to_str(config["drops_api_key"])
    for field in ["smtp_host", "smtp_user", "from_address"]:
        email[field] = _to_str(email[field])
    password = email["smtp_password"]
    email["smtp_password"] = str(password) if _is_scalar(password) else None
    return config


def env_api_key() -> str:
    return os.environ.get("DROPS_API_KEY", "").strip()


def effective_api_key(config: dict) -> str:
    return env_api_key() or config.get("drops_api_key", "")


def export_config() -> str:
    return json.dumps(load_config(), indent=2, ensure_ascii=False)


def parse_import(text: str) -> tuple[dict, list[str]]:
    """Parses an exported JSON file or a legacy config.yml. Secrets the file lacks are kept."""
    try:
        raw = yaml.safe_load(text)
    except (yaml.YAMLError, ValueError, RecursionError):
        return {}, ["The file is neither valid JSON nor valid YAML"]
    if not isinstance(raw, dict):
        return {}, ["The file does not contain a configuration"]

    config = normalize_config(raw)
    current = load_config()
    if not config["drops_api_key"]:
        config["drops_api_key"] = current["drops_api_key"]
    if not config["notifications"]["email"]["smtp_password"]:
        config["notifications"]["email"]["smtp_password"] = current["notifications"]["email"]["smtp_password"]
    return config, validate_config(config)


def migrate_legacy_yaml(path: Path | None = None) -> bool:
    """Imports config.yml once, only while the database holds no settings yet."""
    path = path or LEGACY_CONFIG_PATH
    # Docker creates a directory here if the bind mount source does not exist.
    if not path.is_file():
        return False
    if db.has_settings():
        logger.info(f"{path} is ignored - the configuration is stored in the database")
        return False

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, ValueError, RecursionError) as e:
        # A YAML error's text quotes the offending line, which may hold a password.
        logger.error(f"Could not import {path}: {type(e).__name__}")
        return False
    if not isinstance(raw, dict) or not raw:
        logger.error(f"Could not import {path}: file contains no settings")
        return False

    # config.yml defaulted to 30 minutes when the interval was left out.
    config = normalize_config({"check_interval_minutes": 30, **raw})
    if not db.save_settings(config, only_if_empty=True):
        return False
    logger.info(f"Imported {path} into the database - the file is no longer used")
    for error in validate_config(config):
        logger.warning(f"Imported configuration: {error}")
    return True


def _merge_known(target: dict, raw: dict):
    for key, default in target.items():
        if not isinstance(default, dict) and raw.get(key) is not None:
            target[key] = copy.deepcopy(raw[key])


def _is_scalar(value) -> bool:
    return isinstance(value, (str, int, float))


def _to_str(value):
    return str(value).strip() if _is_scalar(value) else None


def _to_str_list(value):
    if _is_scalar(value):
        value = [value]
    if not isinstance(value, list):
        return None
    items = [str(v).strip() if _is_scalar(v) else None for v in value if v is not None]
    return [item for item in items if item != ""]


def _to_int(value):
    if isinstance(value, str) and value.strip().isdecimal() and len(value.strip()) < 10:
        return int(value)
    return value if _is_scalar(value) else None


def _is_str_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _is_int_in_range(value, low: int, high: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high
