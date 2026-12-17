"""Application logging and global exception handling for ORBIT AI."""

from __future__ import annotations

import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path
from types import TracebackType
from typing import Callable

from services.security_service import sanitize_log_message

ROOT_LOGGER_NAME = "orbit_ai"


class SensitiveDataFilter(logging.Filter):
    """Redacts potential secrets or credentials before records are emitted."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = sanitize_log_message(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {
                    k: sanitize_log_message(str(v)) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
            elif isinstance(record.args, tuple):
                record.args = tuple(
                    sanitize_log_message(a) if isinstance(a, str) else a
                    for a in record.args
                )
        return True


def initialize_logging(log_file: Path, level: str = "INFO") -> logging.Logger:
    """Configure file and console logging for ORBIT AI safely without duplicate handlers."""
    log_file.parent.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger(ROOT_LOGGER_NAME)
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)
    logger.propagate = False

    # Avoid duplicate handlers when re-initialized in tests or restarts.
    if logger.handlers:
        shutdown_logging()

    formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    redact_filter = SensitiveDataFilter()

    file_handler = RotatingFileHandler(
        filename=log_file,
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setLevel(numeric_level)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(redact_filter)

    logger.addHandler(file_handler)
    if sys.stdout is not None:
        console_handler = logging.StreamHandler(stream=sys.stdout)
        console_handler.setLevel(numeric_level)
        console_handler.setFormatter(formatter)
        console_handler.addFilter(redact_filter)
        logger.addHandler(console_handler)
    return logger


def get_logger(name: str) -> logging.Logger:
    """Return a child logger under the ORBIT AI logger hierarchy."""
    clean_name = name.removeprefix(f"{ROOT_LOGGER_NAME}.")
    return logging.getLogger(f"{ROOT_LOGGER_NAME}.{clean_name}")


def shutdown_logging() -> None:
    """Flush and close all active ORBIT AI logging handlers cleanly."""
    logger = logging.getLogger(ROOT_LOGGER_NAME)
    for handler in list(logger.handlers):
        try:
            handler.flush()
            handler.close()
        finally:
            logger.removeHandler(handler)


def install_exception_hook(
    on_unhandled: Callable[[str], None] | None = None,
) -> Callable[[type[BaseException], BaseException, TracebackType | None], None]:
    """Install a global sys.excepthook that logs critical uncaught exceptions."""
    previous_hook = sys.excepthook
    logger = get_logger("exception_hook")

    def _handle_exception(
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_traceback: TracebackType | None,
    ) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            previous_hook(exc_type, exc_value, exc_traceback)
            return

        logger.critical(
            "Unhandled application exception",
            exc_info=(exc_type, exc_value, exc_traceback),
        )
        if on_unhandled is not None:
            on_unhandled(f"{exc_type.__name__}: {exc_value}")

    sys.excepthook = _handle_exception
    return previous_hook
