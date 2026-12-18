"""Shared pytest fixtures for ORBIT AI tests."""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

import pytest
from PySide6.QtWidgets import QApplication

from config.settings import AppSettings, load_settings
from services.logging_service import shutdown_logging


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    """Provide a single QApplication instance across the test suite."""
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


@pytest.fixture()
def isolated_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[AppSettings]:
    """Provide isolated per-test AppSettings without touching real vault keys or env vars."""
    monkeypatch.setenv("ORBIT_AI_CREDENTIAL_NAMESPACE", "ORBIT-AI-PYTEST-ISOLATED")
    for env_key in (
        "ORBIT_AI_GEMINI_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "ORBIT_AI_OPENAI_API_KEY",
        "OPENAI_API_KEY",
    ):
        monkeypatch.delenv(env_key, raising=False)
    settings = load_settings(data_dir=tmp_path / "orbit_test_data", create_dirs=True)
    yield settings
    shutdown_logging()
