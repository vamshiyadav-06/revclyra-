"""Centralized logging configuration for SAP BRIM AI backend."""

import json
import os
import sys
import logging
from datetime import datetime, timezone

from backend.app.config import settings
from backend.app.observability.request_context import RequestIdLogFilter
from backend.app.security.log_safety import PrivacyLogFilter, redact_log_text
from backend.app.services.rag_stages.trace_context import TraceLogFilter

VERBOSE_LOGGERS = (
    "uvicorn.access",
    "sqlalchemy.engine",
    "sqlalchemy.pool",
    "sqlalchemy.dialects",
    "httpx",
    "httpcore",
    "urllib3",
    "watchfiles",
    "passlib",
    "huggingface_hub",
    "transformers",
    "torch",
    "sentence_transformers",
    "google",
    "google.generativeai",
    "google.auth",
    "groq",
    "openai",
    "asyncio",
    "multipart",
)

# uvicorn installs its own handlers on these (propagate=False), so the root handler never sees them.
UVICORN_LOGGERS = ("uvicorn", "uvicorn.error", "uvicorn.access", "uvicorn.asgi")


class AppLogFormatter(logging.Formatter):
    """Clean, consistent formatting for terminal logs."""

    def __init__(self):
        super().__init__(
            fmt="%(asctime)s [%(levelname)s] %(trace_prefix)s%(message)s",
            datefmt="%Y-%m-%d %H:%M:%S"
        )

    def format(self, record: logging.LogRecord) -> str:
        # The trace filter only tags the record (record.trace_id); the prefix is rendered here, for this handler
        # only, so the record's message stays untouched for every other handler.
        trace_id = getattr(record, "trace_id", None)
        record.trace_prefix = f"trace={trace_id} " if trace_id else ""
        return super().format(record)


class JsonLogFormatter(logging.Formatter):
    """One JSON object per line for log collectors (LOG_FORMAT=json): ts (UTC, milliseconds), level, logger,
    message, request_id, trace_id, pid and, when there is one, the exception. The privacy filter runs before any
    formatter, so message and exception text are already redacted; a traceback that reaches this formatter
    unfiltered is redacted here."""

    def format(self, record: logging.LogRecord) -> str:
        if record.exc_info and not record.exc_text:
            record.exc_text = redact_log_text(self.formatException(record.exc_info))
        entry = {
            "ts": datetime.fromtimestamp(record.created, tz=timezone.utc)
            .isoformat(timespec="milliseconds").replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": getattr(record, "request_id", None),
            "trace_id": getattr(record, "trace_id", None),
            "pid": record.process,
        }
        if record.exc_text:
            entry["exception"] = record.exc_text
        return json.dumps(entry, ensure_ascii=False, default=str)


def _json_requested(log_format: str | None) -> bool:
    return (log_format or getattr(settings, "LOG_FORMAT", "") or "text").strip().lower() == "json"


def setup_logging(log_level: str | None = None, log_format: str | None = None) -> None:
    """Initialize and configure centralized application logging. `log_format` (default: the LOG_FORMAT setting)
    is "text" (the terminal format, unchanged) or "json" (one JSON object per line, for production)."""
    log_level_name = (log_level or os.getenv("LOG_LEVEL", "INFO")).upper().strip()
    resolved_level = getattr(logging, log_level_name, logging.INFO)
    json_format = _json_requested(log_format)

    root_logger = logging.getLogger()
    root_logger.setLevel(resolved_level)

    # Avoid duplicate handlers on re-initialization or module reload
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(resolved_level)
    console_handler.setFormatter(JsonLogFormatter() if json_format else AppLogFormatter())
    _add_privacy_filter(console_handler)
    _add_trace_filter(console_handler)
    _add_request_id_filter(console_handler)
    root_logger.addHandler(console_handler)

    # Silence noisy third-party and internal query loggers. Their records still pass the privacy filter:
    # a logger with its own handlers (uvicorn.access under uvicorn) gets the filter on them, the others
    # propagate to the filtered root handler instead of falling through to logging.lastResort.
    target_noise_level = logging.WARNING if resolved_level > logging.DEBUG else logging.DEBUG
    for name in VERBOSE_LOGGERS:
        noisy_logger = logging.getLogger(name)
        noisy_logger.setLevel(target_noise_level)
        if noisy_logger.handlers:
            _filter_logger_handlers(noisy_logger)
        else:
            noisy_logger.propagate = True

    # uvicorn's loggers do not propagate to the root. The handler filters cover the handlers uvicorn
    # installed before this module was imported (`uvicorn backend.app.main:app`); the logger filters keep
    # redacting when uvicorn replaces its handlers afterwards (`uvicorn.run(app)`, reload workers), since
    # logging.config.dictConfig keeps existing logger filters.
    for name in UVICORN_LOGGERS:
        uvicorn_logger = logging.getLogger(name)
        _add_privacy_filter(uvicorn_logger)
        _filter_logger_handlers(uvicorn_logger)
        if json_format:
            # Production log collectors get one format: uvicorn's own lines become JSON too.
            for handler in uvicorn_logger.handlers:
                handler.setFormatter(JsonLogFormatter())
                _add_trace_filter(handler)
                _add_request_id_filter(handler)

    # Records of any logger left without a handler are printed by logging.lastResort.
    if logging.lastResort is not None:
        _add_privacy_filter(logging.lastResort)


def _add_privacy_filter(target: logging.Filterer) -> None:
    if not any(isinstance(existing, PrivacyLogFilter) for existing in target.filters):
        target.addFilter(PrivacyLogFilter())


def _add_trace_filter(target: logging.Filterer) -> None:
    """Tags records with the answer's trace id (rag_stages/trace_context.py); AppLogFormatter renders it. Once per handler."""
    if not any(isinstance(existing, TraceLogFilter) for existing in target.filters):
        target.addFilter(TraceLogFilter())


def _add_request_id_filter(target: logging.Filterer) -> None:
    """Tags records with the HTTP request id (observability/request_context.py). Once per handler."""
    if not any(isinstance(existing, RequestIdLogFilter) for existing in target.filters):
        target.addFilter(RequestIdLogFilter())


def _filter_logger_handlers(logger: logging.Logger) -> None:
    for handler in logger.handlers:
        _add_privacy_filter(handler)
