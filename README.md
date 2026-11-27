# Twitch Drop Notifier

A lightweight Docker service that monitors Twitch drop campaigns for your favorite games, sends you an email notification the moment a new campaign goes live, and ships with a small web UI to check status, edit the configuration, and browse drop history.

![License](https://img.shields.io/badge/license-MIT-blue.svg)
![Docker](https://img.shields.io/badge/docker-ready-2496ED.svg)
![Python](https://img.shields.io/badge/python-3.12-3776AB.svg)

---

## Features

- Monitors multiple games simultaneously
- Sends clean HTML emails with game art, drop rewards, and required watch times
- Remembers already-notified campaigns — no duplicate emails
- Configurable check interval
- Web UI (status, config editor, searchable drop history) — no login required, intended for trusted/local networks
- Extensible notifier system (Discord, Telegram, etc. can be added easily)
- No Twitch developer account required

## How It Works

The service polls the [twitch-drops-api](https://github.com/SunkwiBOT/twitch-drops-api) at a configurable interval, filters results by your configured games, and sends an email for any campaign it hasn't seen before. Seen campaign IDs and the full drop history are stored in a SQLite database on a Docker volume so they survive restarts.

## Requirements

- Docker & Docker Compose
- An email account with SMTP access (e.g. Gmail with an App Password)

## Setup

### 1. Clone the repository

```bash
git clone https://github.com/yourusername/twitch-drop-notifier.git
cd twitch-drop-notifier
```

### 2. Configure

Copy the example config and fill in your values:

```bash
cp config.yml.example config.yml
```

```yaml
# Games to monitor (exact names as shown on Twitch)
games:
  - "Rust"
  - "Path of Exile 2"
  - "World of Warcraft"

# How often to check for new campaigns (in minutes).
# Must be at least 5 minutes if you don't set a DROPS_API_KEY (see below).
check_interval_minutes: 30

notifications:
  email:
    enabled: true
    smtp_host: "smtp.gmail.com"
    smtp_port: 587
    smtp_user: "you@gmail.com"
    smtp_password: "your_app_password"
    from_address: "you@gmail.com"
    to_addresses:
      - "recipient@example.com"
```

> **Gmail users:** You need to create an [App Password](https://myaccount.google.com/apppasswords) (requires 2FA to be enabled). Use this 16-character password as `smtp_password`.

Once the service is running, `games`, `check_interval_minutes`, and the email settings can also be edited from the web UI's **Config** page — it writes back to `config.yml` and the running check loop picks up the change at the start of its next cycle, no restart needed.

### 3. (Optional) Add a drops API key

The drops API allows 1 anonymous request every 5 minutes. A free key raises that to 1 request/minute (more on request). Get one at [drops.sunkwi.com/dashboard](https://drops.sunkwi.com/dashboard) (login via Discord/GitHub/Twitch), then:

```bash
cp .env.example .env
# edit .env and set DROPS_API_KEY=jdk_...
```

Without a key the app runs fine anonymously — just keep `check_interval_minutes` at 5 or above.

### 4. Start

```bash
docker compose up -d
```

### 5. Open the web UI

The UI has no login and its Config page includes your SMTP password, so `docker-compose.yml` binds it to `127.0.0.1` only — not the whole LAN. **Note:** Docker's port publishing bypasses UFW/firewall rules by inserting its own iptables/nftables rules, so a plain `"8080:8080"` binding would expose the UI to your whole network regardless of firewall settings; `127.0.0.1:8080:8080` is the actual protection.

On the machine running the container:

```
http://localhost:8080
```

From another machine, use either:

- **SSH tunnel:** `ssh -L 8080:localhost:8080 user@your-server`, then open `http://localhost:8080` locally
- **Reverse proxy** (e.g. nginx, Caddy, Traefik) in front of `127.0.0.1:8080`, ideally with its own authentication

Pages:

- **Status** — last check time, next check time, active campaign counts, last error
- **Config** — edit monitored games, check interval, test mode, email settings
- **History** — search/filter every drop ever seen, backed by the SQLite database

### 6. Check logs

```bash
docker compose logs -f
```

### 7. Stop

```bash
docker compose down
```

## Email Preview

Each notification includes:

- Game box art
- Campaign name and duration
- A table of all available drops with their item image and required watch time

## Project Structure

```
twitch-drop-notifier/
├── docker-compose.yml
├── Dockerfile
├── config.yml            # Your configuration (not committed)
├── config.yml.example    # Example configuration
├── .env.example          # Example DROPS_API_KEY file
└── app/
    ├── main.py           # Main check loop + web UI startup
    ├── twitch.py         # Drops API client
    ├── db.py             # SQLite persistence (seen campaigns + drop history)
    ├── state.py          # In-memory status shared with the web UI
    ├── config.py         # Config loader, validation & saving
    ├── email_template.html
    ├── notifiers/
    │   ├── base.py       # Abstract notifier base class
    │   └── email.py      # Email notifier
    └── web/
        ├── server.py     # FastAPI app (status, config editor, history)
        └── templates/    # HTML templates
```

## Adding More Notifiers

New notification channels can be added by creating a class in `app/notifiers/` that extends `BaseNotifier` and implements the `send(drops)` method, then enabling it in `main.py`.

```python
# app/notifiers/discord.py
from .base import BaseNotifier

class DiscordNotifier(BaseNotifier):
    def __init__(self, config: dict):
        self.webhook_url = config["webhook_url"]

    @property
    def name(self) -> str:
        return "Discord"

    def send(self, drops: list[dict]) -> None:
        # post to self.webhook_url
        ...
```

## Data Source

Drop campaign data is sourced from the community-maintained [twitch-drops-api](https://github.com/SunkwiBOT/twitch-drops-api) (`https://drops.sunkwi.com/api/twitch/drops`). This project is not affiliated with Twitch.

## License

MIT
