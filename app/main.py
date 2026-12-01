import time
import logging
import threading
from datetime import datetime, timedelta, timezone

import db
import state
from config import effective_api_key, load_config, migrate_legacy_yaml, validate_config
from twitch import TwitchClient, filter_by_games
from notifiers import EmailNotifier
from web.server import run_server

CONFIG_INCOMPLETE = "Bitte Konfiguration in der Web-UI vervollständigen"
CONFIG_RETRY_SECONDS = 10


def build_notifiers(config: dict) -> list:
    notifiers = []
    notif_cfg = config.get("notifications", {})

    if notif_cfg.get("email", {}).get("enabled"):
        notifiers.append(EmailNotifier(notif_cfg["email"]))
        logging.getLogger(__name__).info("Notifier loaded: Email")

    # Add further notifiers here later:
    # if notif_cfg.get("discord", {}).get("enabled"):
    #     from notifiers.discord import DiscordNotifier
    #     notifiers.append(DiscordNotifier(notif_cfg["discord"]))

    return notifiers


def log_campaign_summary(campaign: dict, status: str):
    """Logs a structured summary of a campaign and its drops."""
    logger = logging.getLogger(__name__)
    drops = campaign.get("drops", [])
    ends = campaign.get("ends_at", "?")[:10]

    logger.info(f"  [{status}] {campaign['game']} — {campaign['name']} (until {ends})")
    if drops:
        for drop in drops:
            if drop["type"] == "subscription":
                req = f"sub x{drop['required_subs']}"
            elif drop["type"] == "watch":
                req = _fmt_minutes(drop["required_minutes"])
            else:
                req = "event"
            logger.info(f"           • {drop['name']} ({req})")
    else:
        logger.info(f"           • (no drop details available)")


def check_drops(client: TwitchClient, games: list[str], seen: set, test_mode: bool) -> tuple[list, list, set]:
    """
    Returns:
      - new_drops:  campaigns to notify about (filtered by games, not yet seen)
      - all_active: all active campaigns regardless of game filter (for logging)
      - seen:       updated seen set
    """
    logger = logging.getLogger(__name__)
    logger.info("Fetching all active drop campaigns...")

    all_active = client.get_active_drops()

    if test_mode:
        logger.debug(f"Test mode: received {len(all_active)} total campaigns from API (unfiltered)")
        for campaign in all_active:
            log_campaign_summary(campaign, "TEST")
        return all_active, all_active, seen

    monitored = filter_by_games(all_active, games)
    logger.info(f"Active campaigns total: {len(all_active)} — monitored games: {len(monitored)}")

    new_drops = []
    for campaign in monitored:
        cid = campaign["campaign_id"]
        if cid and cid not in seen:
            log_campaign_summary(campaign, "NEW")
            new_drops.append(campaign)
            seen.add(cid)
        elif cid:
            log_campaign_summary(campaign, "KNOWN")

    return new_drops, all_active, seen


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    logger = logging.getLogger(__name__)

    db.init_db()
    state.update(started_at=state.now_iso())

    migrate_legacy_yaml()

    web_port = load_config()["web_ui_port"]
    threading.Thread(target=run_server, kwargs={"port": web_port}, daemon=True).start()
    logger.info(f"Web UI listening on port {web_port}")

    client = TwitchClient()
    seen = db.load_seen_ids()
    last_config_errors = []

    while True:
        # Re-read at the start of every cycle so changes made in the web UI
        # take effect without restarting the process.
        config = load_config()
        config_errors = validate_config(config)
        state.update(config_errors=config_errors)
        if config_errors:
            if config_errors != last_config_errors:
                logger.warning(f"{CONFIG_INCOMPLETE}: {'; '.join(config_errors)}")
                last_config_errors = config_errors
            state.update(next_check_at=None)
            time.sleep(CONFIG_RETRY_SECONDS)
            continue
        last_config_errors = []
        client.api_key = effective_api_key(config)

        test_mode = config.get("test_mode", False)
        logging.getLogger().setLevel(logging.DEBUG if test_mode else logging.INFO)

        games = config["games"]
        configured_interval = config.get("check_interval_minutes", 30)
        interval = (1 if test_mode else configured_interval) * 60
        notifiers = build_notifiers(config)

        state.update(
            test_mode=test_mode,
            check_interval_minutes=configured_interval,
            monitored_games=games,
        )

        if not notifiers:
            logger.warning("No notifiers enabled - please check the configuration in the web UI")

        if test_mode:
            logger.info("=== Twitch Drop Notifier [TEST MODE] ===")
            logger.info("All games with active drops will be returned (game filter ignored)")
            logger.info("State will not be saved - every run sends notifications")
            logger.info(f"Configured games (reference only): {', '.join(games)}")
            logger.info("Check interval forced to: 1 minute")
            logger.info("Log level forced to: DEBUG")
            seen_for_check = set()
        else:
            logger.info("=== Twitch Drop Notifier ===")
            logger.info(f"Monitored games: {', '.join(games)}")
            logger.info(f"Check interval: {configured_interval} minutes")
            logger.info(f"Known campaigns from state: {len(seen)}")
            seen_for_check = seen

        logger.info("--- Starting drop check ---")
        try:
            new_drops, all_active, seen_for_check = check_drops(client, games, seen_for_check, test_mode)
            state.update(last_error=None)
        except Exception as e:
            logger.error(f"Drop check failed: {e}")
            state.update(last_error=str(e))
            new_drops, all_active = [], []

        if not test_mode:
            seen = seen_for_check
            db.log_new_drops(all_active)

        state.update(
            last_check_at=state.now_iso(),
            last_all_active_count=len(all_active),
            last_monitored_count=len(filter_by_games(all_active, games)) if not test_mode else len(all_active),
            last_new_count=len(new_drops),
        )

        if new_drops:
            logger.info(f"{len(new_drops)} new campaign(s) for monitored games — sending notifications")
            for notifier in notifiers:
                try:
                    notifier.send(new_drops)
                    logger.debug(f"Notifier '{notifier.name}' completed successfully")
                except Exception as e:
                    logger.error(f"Notifier {notifier.name} failed: {e}")
            if not test_mode:
                db.mark_seen([c["campaign_id"] for c in new_drops if c.get("campaign_id")])
                state.update(last_notification_at=state.now_iso())
        else:
            logger.info("No new campaigns for monitored games")

        next_check = "1 minute [TEST MODE]" if test_mode else f"{configured_interval} minutes"
        logger.info(f"Next check in {next_check}")
        next_check_at = datetime.now(timezone.utc) + timedelta(seconds=interval)
        state.update(next_check_at=next_check_at.isoformat())
        time.sleep(interval)


def _fmt_minutes(minutes: int) -> str:
    if minutes < 60:
        return f"{minutes} min"
    hours = minutes // 60
    remaining = minutes % 60
    if remaining == 0:
        return f"{hours} h"
    return f"{hours} h {remaining} min"


if __name__ == "__main__":
    main()
