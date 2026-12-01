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
- Web UI (status, configuration, searchable drop history) with optional login
- Configuration, notified campaigns and history in one SQLite database — one volume to back up
- Extensible notifier system (Discord, Telegram, etc. can be added easily)
- No Twitch developer account required

## How It Works

The service polls the [twitch-drops-api](https://github.com/SunkwiBOT/twitch-drops-api) at a configurable interval, filters results by your configured games, and sends an email for any campaign it hasn't seen before. The configuration, seen campaign IDs and the full drop history are stored in a SQLite database on a Docker volume so they survive restarts.

## Requirements

- Docker & Docker Compose
- An email account with SMTP access (e.g. Gmail with an App Password)

## Setup

### 1. Start the container

For a server, use the published image — see [Deployment](#deployment). To build it yourself:

```bash
git clone https://github.com/Sebastian90746/twitch-drop-notifier.git
cd twitch-drop-notifier
docker compose up -d --build
```

### 2. Open the web UI

<http://localhost:8080> — until a game is configured, the status page asks you to complete the configuration and no checks run.

The development `docker-compose.yml` binds the port to `127.0.0.1`, because published Docker ports bypass UFW. From another machine, use a reverse proxy or an SSH tunnel: `ssh -L 8080:localhost:8080 user@your-server`.

### 3. Configure

On the **Config** page, enter your games (exact names as shown on Twitch), the check interval and your email settings. Changes apply from the next check cycle, without a restart. Saved passwords and keys are never displayed; leave the field empty to keep the saved value.

> **Gmail users:** Create an [App Password](https://myaccount.google.com/apppasswords) (requires 2FA) and use it as the SMTP password.

Campaigns only count as notified once a notification was delivered. If sending fails or no notification channel is enabled, they are reported on a later check.

**Drops API key (optional):** without a key, the API allows 1 request every 5 minutes, so keep the interval at 5 minutes or more. A free key from [drops.sunkwi.com/dashboard](https://drops.sunkwi.com/dashboard) allows 1 request per minute.

### Environment variables

All optional; with Compose, put them in a `.env` file (see `.env.example`).

| Variable | Purpose |
|---|---|
| `DROPS_API_KEY` | Drops API key, overrides the one saved in the web UI |
| `WEB_UI_USER`, `WEB_UI_PASSWORD` | Basic Auth login for the web UI. Set both; with neither set there is no login, with only one set access is refused |

`GET /health` needs no login and is used by the image's health check.

## Deployment

Keep the stack in its own folder outside the repository, e.g. `~/stacks/twitch-drop-notifier/`:

```bash
mkdir -p ~/stacks/twitch-drop-notifier && cd ~/stacks/twitch-drop-notifier
curl -fLo compose.yml https://raw.githubusercontent.com/Sebastian90746/twitch-drop-notifier/main/compose.example.yml
# replace the network name "proxy" with your reverse proxy's network, optionally create .env
docker compose up -d
```

Update:

```bash
docker compose pull && docker compose up -d
```

**Reverse proxy:** the example publishes no port; the proxy reaches the container over the shared network. In Nginx Proxy Manager, create a proxy host for `http://twitch-drop-notifier:8080` and enable SSL. Anyone who can open the web UI can export the SMTP password, so protect it with an NPM access list **or** with `WEB_UI_USER`/`WEB_UI_PASSWORD`. Do not use Basic Auth in both places, since the browser can only send one set of credentials. Proxies must pass the original `Host` header (NPM does), otherwise saving is rejected as a cross-site request.

### Upgrading from `config.yml`

Settings used to live in `config.yml`. They are imported once, if the database contains no settings yet. Afterwards the file is ignored; it is never changed or deleted. Either:

- mount the file for the first start by enabling the commented line in `compose.example.yml`, then remove it again, **or**
- upload the file on the Config page under **Import**.

The volume (`twitch-drop-notifier_drop-notifier-data`) and `/data/drops.db` are unchanged, so history and notified campaigns are kept. The old Compose file must no longer run at the same time.

## Backup & Restore

> **Backups contain secrets:** the database and the exported configuration hold the SMTP password and the API key in plain text. Store them accordingly.

**Everything** (configuration, notified campaigns, history) is in the volume mounted at `/data`, file `drops.db`. The database uses WAL mode, so copying only `drops.db` while the container runs can miss recent changes. Use one of:

```bash
# Consistent copy while running (the image has no sqlite3 command, so this uses Python's equivalent of ".backup")
docker exec twitch-drop-notifier python -c "import sqlite3; s=sqlite3.connect('/data/drops.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d); d.close()"
docker cp twitch-drop-notifier:/data/backup.db ./drops-backup.db
docker exec twitch-drop-notifier rm /data/backup.db

# On the host, if sqlite3 is installed
sqlite3 /path/to/volume/drops.db ".backup drops-backup.db"
```

Or stop the container and copy the whole volume, including `drops.db-wal` and `drops.db-shm` if present.

Restore:

```bash
docker compose stop
docker run --rm -v twitch-drop-notifier_drop-notifier-data:/data -v "$PWD:/backup:ro" python:3.12-slim \
  sh -c "rm -f /data/drops.db-wal /data/drops.db-shm && cp /backup/drops-backup.db /data/drops.db"
docker compose start
```

**Configuration only:** use Export and Import on the Config page.

## Email Preview

Each notification includes:

- Game box art
- Campaign name and duration
- A table of all available drops with their item image and required watch time

## Project Structure

```
twitch-drop-notifier/
├── docker-compose.yml    # Development (local build)
├── compose.example.yml   # Deployment (Docker Hub image)
├── Dockerfile
├── release.sh            # Builds and pushes a release
├── .env.example
├── tests/
└── app/
    ├── main.py           # Main check loop + web UI startup
    ├── twitch.py         # Drops API client
    ├── db.py             # SQLite persistence and schema migrations
    ├── config.py         # Defaults, validation, import/export, config.yml migration
    ├── state.py          # In-memory status shared with the web UI
    ├── healthcheck.py    # Container health check
    ├── email_template.html
    ├── notifiers/
    └── web/              # FastAPI app and templates
```

## Development

Run the tests inside the image:

```bash
docker compose build
docker run --rm -v "$PWD:/src:ro" -w /src -e PYTHONDONTWRITEBYTECODE=1 \
  twitch-drop-notifier-twitch-drop-notifier python -m unittest discover -s tests -t .
```

## Release

Versions follow [Semantic Versioning](https://semver.org): major for incompatible changes, minor for features, patch for fixes. On a clean `main` that is pushed:

```bash
docker login
./release.sh 1.2.3
```

This builds for amd64 and arm64, pushes the tags `1.2.3`, `1.2`, `1` and `latest` to Docker Hub, then creates and pushes the Git tag `v1.2.3`. Use `PLATFORMS=linux/amd64 ./release.sh 1.2.3` to limit the platforms.

Without Docker Desktop (e.g. Docker Engine in WSL), arm64 builds need emulation once: `docker run --privileged --rm tonistiigi/binfmt --install arm64`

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
