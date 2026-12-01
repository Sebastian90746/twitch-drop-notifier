import requests
import logging
import time
from datetime import datetime, timezone

logger = logging.getLogger(__name__)

DROPS_API_URL = "https://drops.sunkwi.com/api/twitch/drops"
MAX_NETWORK_RETRIES = 3
RETRY_DELAY = 10  # seconds between retries, network errors only (not 429)


class FetchError(Exception):
    def __init__(self, message: str, retry_after: int = 0):
        super().__init__(message)
        self.retry_after = retry_after


class TwitchClient:
    def __init__(self, api_key: str | None = None):
        self.api_key = api_key
        self._etag: str | None = None
        self._last_data: dict | None = None

    def get_active_drops(self) -> list[dict]:
        """
        Fetches all currently active drop campaigns (no game filtering - use
        filter_by_games() on the result for that). Raises FetchError if the
        fetch failed or was rate-limited; callers should wait for the next
        scheduled check rather than retrying immediately.
        """
        games = self._fetch()["games"]
        now = datetime.now(timezone.utc)
        active = []

        for game in games:
            for campaign in game.get("rewards", []):
                start = _parse_dt(campaign.get("startAt"))
                end = _parse_dt(campaign.get("endAt"))
                if not (start and end and start <= now <= end):
                    continue

                active.append({
                    "game": game.get("gameDisplayName", "?"),
                    "game_id": game.get("gameId", ""),
                    "campaign_id": campaign.get("id", ""),
                    "name": _build_campaign_name(campaign),
                    "game_box_art_url": game.get("gameBoxArtURL", ""),
                    "start_at": campaign.get("startAt"),
                    "ends_at": campaign.get("endAt"),
                    "drops": _extract_drops(campaign),
                })

        return active

    def _fetch(self) -> dict:
        headers = {}
        if self.api_key:
            headers["X-API-Key"] = self.api_key
        if self._etag:
            headers["If-None-Match"] = self._etag

        for attempt in range(1, MAX_NETWORK_RETRIES + 1):
            try:
                resp = requests.get(DROPS_API_URL, headers=headers, timeout=15)
            except requests.RequestException as e:
                if attempt < MAX_NETWORK_RETRIES:
                    logger.warning(f"Network error fetching drops (attempt {attempt}/{MAX_NETWORK_RETRIES}): {e}")
                    logger.info(f"Retrying in {RETRY_DELAY} seconds...")
                    time.sleep(RETRY_DELAY)
                    continue
                raise FetchError(f"Drops API not reachable after {MAX_NETWORK_RETRIES} attempts: {e}") from e

            key_status = resp.headers.get("X-API-Key-Status")
            if key_status == "invalid":
                logger.warning("The drops API key was rejected by the API and is being treated as anonymous")

            if resp.status_code == 304:
                logger.debug("Drops API: 304 Not Modified, reusing cached response")
                return self._last_data

            if resp.status_code == 429:
                # Rejected requests count against the limit too, so no retry here.
                header = resp.headers.get("Retry-After", "")
                retry_after = int(header) if header.isdecimal() else 0
                raise FetchError(f"Drops API rate limit reached (429), Retry-After: {header or 'unknown'}", retry_after)

            try:
                resp.raise_for_status()
            except requests.HTTPError as e:
                raise FetchError(f"Drops API error: {e}") from e

            try:
                data = resp.json()
            except ValueError as e:
                raise FetchError("Drops API returned invalid JSON") from e
            if not isinstance(data, dict) or not isinstance(data.get("games"), list):
                raise FetchError("Drops API returned an unexpected format")

            self._etag = resp.headers.get("ETag")
            self._last_data = data
            return data


def filter_by_games(campaigns: list[dict], games: list[str]) -> list[dict]:
    """Filters already-fetched active campaigns down to the configured game names."""
    game_names_lower = [g.lower() for g in games]
    matched = []
    for campaign in campaigns:
        campaign_game = campaign.get("game", "").lower()
        if any(g in campaign_game or campaign_game in g for g in game_names_lower):
            matched.append(campaign)
    return matched


def _build_campaign_name(campaign: dict) -> str:
    name = campaign.get("name")
    if name:
        return name
    return f"{campaign.get('game', '?')} Drop Campaign"


def _extract_drops(campaign: dict) -> list[dict]:
    """
    Extracts all drops including time-based and subscription-based ones.
    Each drop carries tbd_id + benefit_id for reliable deduplication in the log.

    Some games reuse the same benefit_id across multiple timeBasedDrops
    (e.g. same item awarded at different watch milestones), so tbd_id is
    required as a tiebreaker.
    """
    drops = []

    for tbd in campaign.get("timeBasedDrops", []):
        minutes = tbd.get("requiredMinutesWatched", 0)
        required_subs = tbd.get("requiredSubs", 0)
        tbd_id = tbd.get("id", "")
        for benefit in tbd.get("benefitEdges", []):
            b = benefit.get("benefit", {})
            drops.append({
                "name": b.get("name", "Unknown Drop"),
                "benefit_id": b.get("id", ""),
                "tbd_id": tbd_id,
                "image_url": b.get("imageAssetURL", ""),
                "required_minutes": minutes,
                "required_subs": required_subs,
                "type": "subscription" if required_subs > 0 else "watch",
            })

    for ebd in campaign.get("eventBasedDrops", []):
        required_subs = ebd.get("requiredSubs", 0)
        ebd_id = ebd.get("id", "")
        for benefit in ebd.get("benefitEdges", []):
            b = benefit.get("benefit", {})
            drops.append({
                "name": b.get("name", "Unknown Drop"),
                "benefit_id": b.get("id", ""),
                "tbd_id": ebd_id,
                "image_url": b.get("imageAssetURL", ""),
                "required_minutes": 0,
                "required_subs": required_subs,
                "type": "subscription" if required_subs > 0 else "event",
            })

    drops.sort(key=lambda d: (d["required_minutes"], d["name"].lower()))
    return drops


def _parse_dt(dt_str: str | None) -> datetime | None:
    if not dt_str:
        return None
    try:
        return datetime.fromisoformat(dt_str.replace("Z", "+00:00"))
    except ValueError:
        return None
