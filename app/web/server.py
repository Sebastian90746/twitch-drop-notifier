import base64
import binascii
import logging
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

import db
import state
from config import env_api_key, export_config, load_config, parse_import, save_config, validate_config

logger = logging.getLogger(__name__)

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))

app = FastAPI(title="Twitch Drop Notifier", docs_url=None, redoc_url=None, openapi_url=None)

HISTORY_PAGE_SIZE = 50
MAX_IMPORT_BYTES = 256 * 1024


def _credentials() -> tuple[str, str]:
    return os.environ.get("WEB_UI_USER", ""), os.environ.get("WEB_UI_PASSWORD", "")


def _is_authorized(request: Request) -> bool:
    user, password = _credentials()
    if not user and not password:
        return True
    if not user or not password:
        return False  # half-configured login: refuse instead of silently running open
    scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "basic":
        return False
    try:
        given = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        return False
    return secrets.compare_digest(given, f"{user}:{password}".encode())


def _is_cross_site(request: Request) -> bool:
    """Browsers attach Basic Auth to cross-site form posts too, so those need rejecting."""
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site:
        return fetch_site not in ("same-origin", "none")
    origin = request.headers.get("origin")
    if not origin:
        return False
    hosts = (request.headers.get("host"), request.headers.get("x-forwarded-host"))
    return urlsplit(origin).netloc not in hosts


@app.middleware("http")
async def protect(request: Request, call_next):
    if request.url.path != "/health":
        if not _is_authorized(request):
            return PlainTextResponse(
                "Login required", status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="Twitch Drop Notifier", charset="UTF-8"'},
            )
        if request.method not in ("GET", "HEAD") and _is_cross_site(request):
            return PlainTextResponse("Cross-site request rejected", status_code=403)
    return await call_next(request)


@app.get("/health")
def health():
    try:
        db.ping()
    except Exception as e:
        logger.error(f"Health check failed: {e}")
        return JSONResponse({"status": "error"}, status_code=503)
    return {"status": "ok"}


@app.get("/")
def status_page(request: Request):
    return templates.TemplateResponse(
        "status.html",
        {"request": request, "active_page": "status", "status": state.get()},
    )


def _render_config(request: Request, config: dict, errors: list[str] = (), message: str = ""):
    stored = load_config()
    email = config["notifications"]["email"]
    return templates.TemplateResponse(
        "config.html",
        {
            "request": request,
            "active_page": "config",
            "message": message,
            "errors": errors,
            "games_text": "\n".join(config["games"] or []),
            "test_mode": config["test_mode"],
            "check_interval_minutes": config["check_interval_minutes"],
            "email": email,
            "to_addresses_text": "\n".join(email["to_addresses"] or []),
            "has_smtp_password": bool(stored["notifications"]["email"]["smtp_password"]),
            "has_api_key": bool(stored["drops_api_key"]),
            "api_key_from_env": bool(env_api_key()),
        },
        status_code=400 if errors else 200,
    )


@app.get("/config")
def config_page(request: Request, saved: bool = False, imported: bool = False):
    message = "Configuration imported." if imported else "Configuration saved." if saved else ""
    return _render_config(request, load_config(), message=message)


@app.post("/config")
def save_config_page(
    request: Request,
    games: str = Form(""),
    test_mode: bool = Form(False),
    check_interval_minutes: str = Form(""),
    drops_api_key: str = Form(""),
    clear_api_key: bool = Form(False),
    email_enabled: bool = Form(False),
    smtp_host: str = Form(""),
    smtp_port: str = Form(""),
    smtp_user: str = Form(""),
    smtp_password: str = Form(""),
    from_address: str = Form(""),
    to_addresses: str = Form(""),
):
    config = load_config()
    email = config["notifications"]["email"]

    config["games"] = [line.strip() for line in games.splitlines() if line.strip()]
    config["test_mode"] = test_mode
    config["check_interval_minutes"] = _int_or_text(check_interval_minutes)
    if clear_api_key:
        config["drops_api_key"] = ""
    elif drops_api_key.strip():
        config["drops_api_key"] = drops_api_key.strip()

    email["enabled"] = email_enabled
    email["smtp_host"] = smtp_host.strip()
    email["smtp_port"] = _int_or_text(smtp_port)
    email["smtp_user"] = smtp_user.strip()
    if smtp_password:
        email["smtp_password"] = smtp_password
    email["from_address"] = from_address.strip()
    email["to_addresses"] = [line.strip() for line in to_addresses.splitlines() if line.strip()]

    errors = validate_config(config)
    if errors:
        return _render_config(request, config, errors=errors)

    save_config(config)
    logger.info("Configuration updated via web UI")
    return RedirectResponse(url="/config?saved=1", status_code=303)


def _int_or_text(value: str):
    try:
        return int(value)
    except ValueError:
        return value


@app.get("/config/export")
def export_config_file():
    filename = f"twitch-drop-notifier-config-{datetime.now(timezone.utc):%Y-%m-%d}.json"
    return Response(
        export_config(),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )


@app.post("/config/import")
def import_config_file(request: Request, file: UploadFile = File(...)):
    data = file.file.read(MAX_IMPORT_BYTES + 1)
    if len(data) > MAX_IMPORT_BYTES:
        return _render_config(request, load_config(), errors=["The file is too large"])
    try:
        config, errors = parse_import(data.decode("utf-8-sig"))
    except UnicodeDecodeError:
        errors = ["The file is not a UTF-8 text file"]
    if errors:
        return _render_config(request, load_config(), errors=errors)

    save_config(config)
    logger.info("Configuration imported via web UI")
    return RedirectResponse(url="/config?imported=1", status_code=303)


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


def run_server(host: str = "0.0.0.0", port: int = 8080):
    user, password = _credentials()
    if not user and not password:
        logger.warning("Web UI has no login - set WEB_UI_USER and WEB_UI_PASSWORD to protect it")
    elif not user or not password:
        logger.error("Only one of WEB_UI_USER / WEB_UI_PASSWORD is set - web UI access is refused")
    uvicorn.run(app, host=host, port=port, log_level="warning")
