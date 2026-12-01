import logging
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import db

logging.disable(logging.CRITICAL)


class DbTestCase(unittest.TestCase):
    """Runs every test against its own empty database, without any env settings."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        patches = [
            mock.patch.object(db, "DB_FILE", self.dir / "drops.db"),
            mock.patch.dict(os.environ),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        for name in ["DROPS_API_KEY", "WEB_UI_USER", "WEB_UI_PASSWORD"]:
            os.environ.pop(name, None)
        db.init_db()
