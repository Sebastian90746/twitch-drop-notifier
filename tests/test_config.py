import os
import sqlite3

import config
import db
from tests.base import DbTestCase

LEGACY_YAML = """
games:
  - "Rust"
  - 2048
check_interval_minutes: 45
test_mode: false
notifications:
  email:
    enabled: true
    smtp_host: "smtp.example.com"
    smtp_port: 587
    smtp_user: "me@example.com"
    smtp_password: "s3cret "
    from_address: "me@example.com"
    to_addresses:
      - "you@example.com"
"""


class SchemaTest(DbTestCase):
    def test_init_is_idempotent(self):
        config.save_config({"games": ["Rust"]})
        db.init_db()
        self.assertEqual(config.load_config()["games"], ["Rust"])

    def test_unversioned_database_keeps_its_data(self):
        db.DB_FILE.unlink()
        conn = sqlite3.connect(db.DB_FILE)
        conn.execute("CREATE TABLE seen_campaigns (campaign_id TEXT PRIMARY KEY, first_seen_at TEXT NOT NULL)")
        conn.execute("INSERT INTO seen_campaigns VALUES ('c1', 'now')")
        conn.commit()
        conn.close()
        db.init_db()
        self.assertEqual(db.load_seen_ids(), {"c1"})
        self.assertFalse(db.has_settings())

    def test_newer_schema_is_left_alone(self):
        conn = sqlite3.connect(db.DB_FILE)
        conn.execute("PRAGMA user_version = 99")
        conn.close()
        db.init_db()
        conn = sqlite3.connect(db.DB_FILE)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], 99)
        conn.close()


class LoadSaveTest(DbTestCase):
    def test_defaults_on_empty_database(self):
        loaded = config.load_config()
        self.assertEqual(loaded, config.DEFAULT_CONFIG)
        self.assertEqual(loaded["games"], [])
        self.assertEqual(loaded["check_interval_minutes"], 15)
        self.assertFalse(loaded["notifications"]["email"]["enabled"])
        self.assertEqual(config.validate_config(loaded), ["No games configured under 'games'"])

    def test_loading_does_not_write_settings(self):
        config.load_config()
        self.assertFalse(db.has_settings())

    def test_defaults_are_not_shared(self):
        config.load_config()["games"].append("Rust")
        self.assertEqual(config.load_config()["games"], [])

    def test_round_trip(self):
        original = config.load_config()
        original["games"] = ["Pokémon", "Rust"]
        original["notifications"]["email"]["smtp_password"] = " pa$$ "
        config.save_config(original)
        self.assertEqual(config.load_config(), original)

    def test_blank_games_are_dropped(self):
        self.assertEqual(config.normalize_config({"games": ["", "  ", "Rust"]})["games"], ["Rust"])

    def test_invalid_values_are_reported(self):
        for raw in [
            {"check_interval_minutes": 0}, {"check_interval_minutes": "soon"}, {"check_interval_minutes": True},
            {"games": {"a": 1}}, {"games": [["nested"]]}, {"test_mode": "yes"},
            {"drops_api_key": "a\nb"}, {"notifications": {"email": {"smtp_port": 99999}}},
        ]:
            with self.subTest(raw=raw):
                self.assertTrue(config.validate_config(config.normalize_config({"games": ["Rust"], **raw})))

    def test_enabled_email_needs_all_fields(self):
        raw = {"games": ["Rust"], "notifications": {"email": {"enabled": True}}}
        self.assertIn("notifications.email.smtp_host is missing",
                      config.validate_config(config.normalize_config(raw)))

    def test_env_api_key_wins(self):
        stored = {"drops_api_key": "stored"}
        self.assertEqual(config.effective_api_key(stored), "stored")
        os.environ["DROPS_API_KEY"] = "env"
        self.assertEqual(config.effective_api_key(stored), "env")
        os.environ["DROPS_API_KEY"] = ""
        self.assertEqual(config.effective_api_key(stored), "stored")


class LegacyMigrationTest(DbTestCase):
    def setUp(self):
        super().setUp()
        self.path = self.dir / "config.yml"

    def test_import(self):
        self.path.write_text(LEGACY_YAML)
        self.assertTrue(config.migrate_legacy_yaml(self.path))
        loaded = config.load_config()
        self.assertEqual(loaded["games"], ["Rust", "2048"])
        self.assertEqual(loaded["check_interval_minutes"], 45)
        self.assertEqual(loaded["notifications"]["email"]["smtp_password"], "s3cret ")
        self.assertEqual(config.validate_config(loaded), [])
        self.assertEqual(self.path.read_text(), LEGACY_YAML)

    def test_runs_only_once(self):
        self.path.write_text(LEGACY_YAML)
        config.migrate_legacy_yaml(self.path)
        config.save_config({"games": ["Minecraft"]})
        self.assertFalse(config.migrate_legacy_yaml(self.path))
        self.assertEqual(config.load_config()["games"], ["Minecraft"])

    def test_keeps_the_old_default_interval(self):
        self.path.write_text("games: [Rust]")
        config.migrate_legacy_yaml(self.path)
        self.assertEqual(config.load_config()["check_interval_minutes"], 30)

    def test_incomplete_file_is_still_imported(self):
        self.path.write_text("games: [Rust]\nnotifications: {email: {enabled: true}}")
        self.assertTrue(config.migrate_legacy_yaml(self.path))
        self.assertTrue(config.validate_config(config.load_config()))

    def test_unusable_files_leave_the_database_empty(self):
        for text in ["", "games: [", "- a list", "just text"]:
            with self.subTest(text=text):
                self.path.write_text(text)
                self.assertFalse(config.migrate_legacy_yaml(self.path))
                self.assertFalse(db.has_settings())

    def test_missing_file_and_directory(self):
        self.assertFalse(config.migrate_legacy_yaml(self.path))
        self.path.mkdir()
        self.assertFalse(config.migrate_legacy_yaml(self.path))


class ImportExportTest(DbTestCase):
    def test_round_trip(self):
        original = config.normalize_config({"games": ["Rust"], "drops_api_key": "jdk_x"})
        config.save_config(original)
        exported = config.export_config()
        config.save_config({"games": ["Other"]})
        self.assertEqual(config.parse_import(exported), (original, []))

    def test_accepts_legacy_yaml_and_keeps_missing_secrets(self):
        config.save_config({"games": ["x"], "drops_api_key": "jdk_x"})
        imported, errors = config.parse_import(LEGACY_YAML)
        self.assertEqual(errors, [])
        self.assertEqual(imported["drops_api_key"], "jdk_x")

    def test_rejects_unusable_files(self):
        for text in ["", "[1]", "{", "{}", '{"foo": 1}', "\x00"]:
            with self.subTest(text=text):
                self.assertTrue(config.parse_import(text)[1])
