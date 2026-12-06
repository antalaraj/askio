"""Pytest configuration ensuring unit/API suites never touch developer Neon DBs."""

import os
import tempfile
from pathlib import Path

_UNIT_DB_PATH = Path(tempfile.gettempdir()) / "askio_pytest_default.db"


def pytest_configure(config):
    """Force isolated SQLite for module-level app imports before load_dotenv() runs."""
    os.environ["DATABASE_URL"] = f"sqlite:///{_UNIT_DB_PATH.as_posix()}"
    os.environ.pop("DATABASE_URL_UNPOOLED", None)
