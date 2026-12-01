import os
import socket
import threading
import time
import unittest
from unittest import mock

import requests

import config
import db
from tests.base import DbTestCase

try:
    import uvicorn
    from web.server import app
except ImportError:
    app = None


@unittest.skipIf(app is None, "web dependencies not installed")
class WebTest(DbTestCase):
    @classmethod
    def setUpClass(cls):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        cls.url = f"http://127.0.0.1:{sock.getsockname()[1]}"
        cls.server = uvicorn.Server(uvicorn.Config(app, log_level="critical"))
        cls.thread = threading.Thread(target=cls.server.run, kwargs={"sockets": [sock]}, daemon=True)
        cls.thread.start()
        while not cls.server.started:
            time.sleep(0.01)

    @classmethod
    def tearDownClass(cls):
        cls.server.should_exit = True
        cls.thread.join()

    def setUp(self):
        super().setUp()
        config.save_config({
            "games": ["Rust"], "drops_api_key": "jdk_secret",
            "notifications": {"email": {"smtp_password": "smtp_secret"}},
        })

    def get(self, path, **kwargs):
        return requests.get(self.url + path, **kwargs)

    def post(self, path, **kwargs):
        return requests.post(self.url + path, allow_redirects=False, **kwargs)

    def form(self, **fields):
        return {"games": "Rust", "check_interval_minutes": "20", "smtp_port": "587", **fields}

    def test_pages(self):
        for path in ["/", "/config", "/history", "/health"]:
            self.assertEqual(self.get(path).status_code, 200, path)

    def test_works_with_empty_database(self):
        db.save_settings({})
        self.assertEqual(self.get("/config").status_code, 200)

    def test_secrets_are_never_rendered(self):
        for response in [self.get("/config"), self.post("/config", data=self.form(games="", smtp_password="typed"))]:
            for secret in ["jdk_secret", "smtp_secret", "typed"]:
                self.assertNotIn(secret, response.text)

    def test_empty_secrets_are_kept(self):
        self.assertEqual(self.post("/config", data=self.form(smtp_password="", drops_api_key="")).status_code, 303)
        stored = config.load_config()
        self.assertEqual(stored["check_interval_minutes"], 20)
        self.assertEqual(stored["drops_api_key"], "jdk_secret")
        self.assertEqual(stored["notifications"]["email"]["smtp_password"], "smtp_secret")

    def test_secrets_can_be_replaced_and_removed(self):
        self.post("/config", data=self.form(smtp_password="new", clear_api_key="on"))
        stored = config.load_config()
        self.assertEqual(stored["drops_api_key"], "")
        self.assertEqual(stored["notifications"]["email"]["smtp_password"], "new")

    def test_invalid_form_is_not_saved(self):
        for bad in [{"games": ""}, {"check_interval_minutes": ""}, {"email_enabled": "on"}]:
            response = self.post("/config", data=self.form(**bad))
            self.assertEqual(response.status_code, 400)
            self.assertIn("was not saved", response.text)
        self.assertEqual(config.load_config()["check_interval_minutes"], 15)

    def test_env_api_key_is_shown_as_such(self):
        os.environ["DROPS_API_KEY"] = "env_secret"
        text = self.get("/config").text
        self.assertIn("per Umgebung gesetzt", text)
        self.assertNotIn("env_secret", text)
        self.assertNotIn("env_secret", self.get("/config/export").text)

    def test_export_and_import(self):
        exported = self.get("/config/export")
        self.assertIn("attachment", exported.headers["content-disposition"])
        before = config.load_config()
        config.save_config({"games": ["Other"]})
        self.assertEqual(self.post("/config/import", files={"file": exported.content}).status_code, 303)
        self.assertEqual(config.load_config(), before)

    def test_bad_import_changes_nothing(self):
        before = config.load_config()
        for content in [b"", b"{}", b"\xff\xfe", b"x" * 300_000]:
            self.assertEqual(self.post("/config/import", files={"file": ("f", content)}).status_code, 400)
        self.assertEqual(config.load_config(), before)

    def test_login(self):
        os.environ.update(WEB_UI_USER="admin", WEB_UI_PASSWORD="pä:ss")
        good = ("admin".encode(), "pä:ss".encode())
        for path in ["/", "/config", "/config/export", "/history", "/openapi.json"]:
            self.assertEqual(self.get(path).status_code, 401, path)
        self.assertEqual(self.get("/", auth=("admin", "wrong")).status_code, 401)
        self.assertEqual(self.get("/", headers={"Authorization": "Basic ???"}).status_code, 401)
        self.assertEqual(self.get("/", auth=good).status_code, 200)
        self.assertEqual(self.post("/config", data=self.form()).status_code, 401)
        self.assertEqual(self.get("/health").status_code, 200)

    def test_half_configured_login_refuses_access(self):
        os.environ["WEB_UI_PASSWORD"] = "x"
        self.assertEqual(self.get("/").status_code, 401)

    def test_cross_site_posts_are_rejected(self):
        for headers in [{"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}, {"Origin": "null"}]:
            self.assertEqual(self.post("/config", data=self.form(), headers=headers).status_code, 403)
        for headers in [{"Origin": self.url}, {"Sec-Fetch-Site": "same-origin"},
                        {"Origin": "https://drops.lan", "X-Forwarded-Host": "drops.lan"}]:
            self.assertEqual(self.post("/config", data=self.form(), headers=headers).status_code, 303)

    def test_health_reports_database_failure(self):
        with mock.patch.object(db, "ping", side_effect=OSError("disk")):
            self.assertEqual(self.get("/health").status_code, 503)
