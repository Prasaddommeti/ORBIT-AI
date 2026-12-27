"""Tests for central configuration, logging, and security boundaries."""

from __future__ import annotations

from pathlib import Path

import pytest

from config.settings import APP_NAME, APP_VERSION, get_default_data_dir, load_settings
from services.logging_service import get_logger, initialize_logging, shutdown_logging
from services.security_service import NoOpCredentialStore, validate_user_input


def test_settings_load_with_temp_data_dir(tmp_path: Path) -> None:
    target_dir = tmp_path / "orbit_data"
    settings = load_settings(data_dir=target_dir, create_dirs=True)

    assert settings.app_name == APP_NAME
    assert settings.version == APP_VERSION
    assert settings.data_dir == target_dir.resolve()
    assert settings.db_path.parent.exists()
    assert settings.log_dir.exists()
    assert settings.ai_provider.provider_name == "unconfigured"


def test_default_data_dir_respects_localappdata(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("ORBIT_AI_DATA_DIR", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))

    resolved = get_default_data_dir()
    assert resolved == (tmp_path / "ORBIT-AI").resolve()


def test_logging_writes_and_redacts_secrets(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "orbit_ai.log"
    initialize_logging(log_file=log_file, level="INFO")
    try:
        logger = get_logger("test_security")
        logger.info("Test startup ok; api_key=supersecret123456")
        logger.info("Synthetic token AIzaSyFakeTokenForTest1234567890 and AQ.FakeTokenForTest1234567890")
        logger.info("Synthetic openai token sk-proj-FakeProjectToken_1234567890abcdef")
    finally:
        shutdown_logging()

    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "Test startup ok" in content
    assert "supersecret123456" not in content
    assert "AIzaSyFakeTokenForTest1234567890" not in content
    assert "AQ.FakeTokenForTest1234567890" not in content
    assert "sk-proj-FakeProjectToken_1234567890abcdef" not in content
    assert "[REDACTED]" in content


def test_input_validation_and_noop_credential_store() -> None:
    ok, cleaned, err = validate_user_input("   Hello ORBIT\x00  ")
    assert ok is True
    assert cleaned == "Hello ORBIT"
    assert err == ""

    empty_ok, _, empty_err = validate_user_input("   ")
    assert empty_ok is False
    assert empty_err

    store = NoOpCredentialStore()
    with pytest.raises(NotImplementedError):
        store.set_secret("openai_key", "sk-test")
