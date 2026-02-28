"""Structured JSON logger."""

import json
import logging
import sys
from datetime import datetime, timezone


class _JsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # Merge extra structured fields attached by StructuredLogger.
        if hasattr(record, "_extra"):
            payload.update(record._extra)  # type: ignore[attr-defined]
        if record.exc_info and record.exc_info[1]:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


class StructuredLogger:
    """Thin wrapper around stdlib Logger that passes keyword args as structured fields."""

    def __init__(self, logger: logging.Logger):
        self._logger = logger

    def _log(self, level: int, msg: str, **kwargs):
        extra = {"_extra": kwargs} if kwargs else {}
        self._logger.log(level, msg, extra=extra)

    def debug(self, msg: str, **kwargs):
        self._log(logging.DEBUG, msg, **kwargs)

    def info(self, msg: str, **kwargs):
        self._log(logging.INFO, msg, **kwargs)

    def warning(self, msg: str, **kwargs):
        self._log(logging.WARNING, msg, **kwargs)

    def error(self, msg: str, **kwargs):
        self._log(logging.ERROR, msg, **kwargs)


_handler = logging.StreamHandler(sys.stderr)
_handler.setFormatter(_JsonFormatter())


def get_logger(name: str) -> StructuredLogger:
    """Return a structured JSON logger.

    Args:
        name: Logger name, typically ``__name__``.
    """
    lg = logging.getLogger(name)
    if not lg.handlers:
        lg.addHandler(_handler)
        lg.setLevel(logging.DEBUG)
        lg.propagate = False
    return StructuredLogger(lg)
