import logging
from pathlib import Path

import uvicorn
from fastapi import FastAPI, Form, Request
from fastapi.responses import RedirectResponse
from fastapi.templating import Jinja2Templates

import db
import state
from config import load_config, save_config, validate_config, CONFIG_PATH

logger = logging.getLogger(__name__)

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

app = FastAPI(title="Twitch Drop Notifier")

HISTORY_PAGE_SIZE = 50


@app.get("/")
def status_page(request: Request):
    return templates.TemplateResponse(
        "status.html",
        {"request": request, "active_page": "status", "status": state.get()},
    )


@app.get("/config")
def config_page(request: Request, saved: bool = False):
    config = load_config(exit_on_error=False) or {}
    email = config.get("notifications", {}).get("email", {})
    return templates.TemplateResponse(
        "config.html",
        {
            "request": request,
            "active_page": "config",
            "saved": saved,
            "errors": [],
            "games_text": "\n".join(config.get("games", [])),
            "test_mode": config.get("test_mode", False),
            "check_interval_minutes": config.get("check_interval_minutes", 30),
            "email": email,
            "to_addresses_text": "\n".join(email.get("to_addresses", [])),
        },
    )


@app.post("/config")
def save_config_page(
    request: Request,
    games: str = Form(""),
    test_mode: bool = Form(False),
    check_interval_minutes: int = Form(30),
    email_enabled: bool = Form(False),
    smtp_host: str = Form(""),
    smtp_port: int = Form(587),
    smtp_user: str = Form(""),
    smtp_password: str = Form(""),
    from_address: str = Form(""),
    to_addresses: str = Form(""),
):
    config = load_config(exit_on_error=False) or {}

    config["games"] = [line.strip() for line in games.splitlines() if line.strip()]
    config["test_mode"] = test_mode
    config["check_interval_minutes"] = check_interval_minutes

    config.setdefault("notifications", {})
    config["notifications"]["email"] = {
        "enabled": email_enabled,
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        "smtp_user": smtp_user,
        "smtp_password": smtp_password,
        "from_address": from_address,
        "to_addresses": [line.strip() for line in to_addresses.splitlines() if line.strip()],
    }

    errors = validate_config(config)
    if errors:
        email = config["notifications"]["email"]
        return templates.TemplateResponse(
            "config.html",
            {
                "request": request,
                "active_page": "config",
                "saved": False,
                "errors": errors,
                "games_text": games,
                "test_mode": test_mode,
                "check_interval_minutes": check_interval_minutes,
                "email": email,
                "to_addresses_text": to_addresses,
            },
        )

    save_config(config, CONFIG_PATH)
    logger.info("Configuration updated via web UI")
    return RedirectResponse(url="/config?saved=1", status_code=303)


@app.get("/history")
def history_page(request: Request, game: str = "", type: str = "", q: str = "", page: int = 1):
    page = max(page, 1)
    offset = (page - 1) * HISTORY_PAGE_SIZE

    rows = db.query_drop_log(
        game=game or None,
        drop_type=type or None,
        search=q or None,
        limit=HISTORY_PAGE_SIZE + 1,
        offset=offset,
    )
    has_more = len(rows) > HISTORY_PAGE_SIZE
    rows = rows[:HISTORY_PAGE_SIZE]

    return templates.TemplateResponse(
        "history.html",
        {
            "request": request,
            "active_page": "history",
            "rows": rows,
            "games": db.list_games_in_log(),
            "game": game,
            "drop_type": type,
            "search": q,
            "page": page,
            "has_more": has_more,
        },
    )


class _ThreadSafeServer(uvicorn.Server):
    """uvicorn.Server installs SIGINT/SIGTERM handlers by default, which only
    works in the main thread. The web UI runs in a background thread
    alongside the polling loop, so signal handling is left to main.py."""

    def install_signal_handlers(self):
        pass


def run_server(host: str = "0.0.0.0", port: int = 8080):
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    _ThreadSafeServer(config=config).run()
