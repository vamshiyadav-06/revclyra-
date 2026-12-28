"""Optimizer configuration: environment defaults, admin overrides stored in token_optimizer_settings (row id 1,
shared by every worker, re-read at most every RELOAD_SECONDS), validation of admin changes.

Budget profiles are in TOKENS and their input SECTIONS sum to at most their total. "overhead" is the room for the
prompt's own scaffolding (section headers, task block, answer guidance); "memory" is recalled memory from earlier chats.
Per profile, outside the total: "output" = max output tokens for answers of that complexity (a ceiling, never a target),
"rag_chunks" / "rag_chunk_tokens" = most passages kept and the size each is compressed to. See budget.py.
"""

import copy
import json
import logging
import os
import threading
import time
from typing import Any, Dict, Optional, Tuple

from backend.app.config import settings

logger = logging.getLogger(__name__)

RELOAD_SECONDS = 10.0
SECTIONS = ("system", "summary", "history", "memory", "rag", "question", "overhead")
MODES = ("on", "shadow", "off")
INSTRUCTION_PROFILES = ("compact", "full")
REASONING_EFFORTS = ("low", "default")

DEFAULT_PROFILES: Dict[str, Dict[str, int]] = {
    "SIMPLE": {"total": 2150, "system": 300, "summary": 200, "history": 500, "memory": 150, "rag": 500, "question": 200,
               "overhead": 300, "output": 2048, "rag_chunks": 3, "rag_chunk_tokens": 300},
    "MEDIUM": {"total": 4300, "system": 400, "summary": 400, "history": 900, "memory": 300, "rag": 1500, "question": 300,
               "overhead": 500, "output": 4096, "rag_chunks": 5, "rag_chunk_tokens": 400},
    "COMPLEX": {"total": 6500, "system": 500, "summary": 700, "history": 1000, "memory": 500, "rag": 3000, "question": 300,
                "overhead": 500, "output": 8192, "rag_chunks": 7, "rag_chunk_tokens": 450},
}
PROFILE_LIMITS = {"output": (256, 65536), "rag_chunks": (1, 20), "rag_chunk_tokens": (80, 2000)}
DEFAULT_BUDGET = {"system": 500, "summary": 500, "history": 1500, "rag": 2000, "question": 500}

# Context windows (input + output) in tokens. Conservative defaults; override with TOKEN_OPTIMIZER_CONTEXT_WINDOWS
# ({"provider:model" or "provider": tokens}). Unknown models get the provider default, then DEFAULT_WINDOW.
DEFAULT_WINDOWS = {"groq": 131072, "gemini": 1048576, "openrouter": 32768}
DEFAULT_WINDOW = 32768


def _env_json(name: str) -> Dict[str, Any]:
    raw = (os.getenv(name) or getattr(settings, name, "") or "").strip()
    if not raw:
        return {}
    try:
        value = json.loads(raw)
        return value if isinstance(value, dict) else {}
    except Exception:
        logger.error("%s is not valid JSON; ignored", name)
        return {}


def _choice(value: Any, allowed, default: str) -> str:
    text = str(value or default).strip().lower()
    return text if text in allowed else default


def env_defaults() -> Dict[str, Any]:
    profiles = copy.deepcopy(DEFAULT_PROFILES)
    for name, values in _env_json("TOKEN_OPTIMIZER_PROFILES").items():
        if name.upper() in profiles and isinstance(values, dict):
            profiles[name.upper()].update({k: int(v) for k, v in values.items() if k in profiles[name.upper()]})
    mode = str(getattr(settings, "TOKEN_OPTIMIZER_MODE", "on") or "on").strip().lower()
    return {
        "mode": mode if mode in MODES else "on",
        "rollout_percent": int(getattr(settings, "TOKEN_OPTIMIZER_ROLLOUT_PERCENT", 100)),
        "instruction_profile": _choice(getattr(settings, "TOKEN_OPTIMIZER_INSTRUCTION_PROFILE", "compact"),
                                       INSTRUCTION_PROFILES, "compact"),
        "simple_reasoning_effort": _choice(getattr(settings, "TOKEN_OPTIMIZER_SIMPLE_REASONING_EFFORT", "low"),
                                           REASONING_EFFORTS, "low"),
        "profiles": profiles,
        "history_messages": int(getattr(settings, "TOKEN_OPTIMIZER_HISTORY_MESSAGES", 6)),
        "rag_min_chunks": int(getattr(settings, "TOKEN_OPTIMIZER_RAG_MIN_CHUNKS", 3)),
        "rag_max_chunks": int(getattr(settings, "TOKEN_OPTIMIZER_RAG_MAX_CHUNKS", 5)),
        "rag_chunk_tokens": int(getattr(settings, "TOKEN_OPTIMIZER_RAG_CHUNK_TOKENS", 450)),
        "rag_min_relevance": float(getattr(settings, "TOKEN_OPTIMIZER_RAG_MIN_RELEVANCE", 0.05)),
        "summary_max_tokens": int(getattr(settings, "TOKEN_OPTIMIZER_SUMMARY_MAX_TOKENS", 700)),
        "output_reserve_tokens": int(getattr(settings, "TOKEN_OPTIMIZER_OUTPUT_RESERVE_TOKENS", 4096)),
        "strict_total": str(getattr(settings, "TOKEN_OPTIMIZER_STRICT_TOTAL", "false")).lower() in ("1", "true", "yes"),
        "context_windows": {**DEFAULT_WINDOWS, **{k: int(v) for k, v in _env_json("TOKEN_OPTIMIZER_CONTEXT_WINDOWS").items()}},
    }


def validate_overrides(raw: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """(clean overrides, error). Only known keys; budgets positive and each profile's sections within its total."""
    clean: Dict[str, Any] = {}
    if not isinstance(raw, dict):
        return {}, "settings must be an object"
    if "mode" in raw:
        if raw["mode"] not in MODES:
            return {}, f"mode must be one of {', '.join(MODES)}"
        clean["mode"] = raw["mode"]
    ints = {"rollout_percent": (0, 100), "history_messages": (1, 20), "rag_min_chunks": (1, 12),
            "rag_max_chunks": (1, 20), "rag_chunk_tokens": (100, 2000), "summary_max_tokens": (50, 4000),
            "output_reserve_tokens": (256, 65536)}
    for key, (low, high) in ints.items():
        if key in raw and raw[key] is not None:
            try:
                value = int(raw[key])
            except (TypeError, ValueError):
                return {}, f"{key} must be a number"
            if not low <= value <= high:
                return {}, f"{key} must be between {low} and {high}"
            clean[key] = value
    if "rag_min_relevance" in raw and raw["rag_min_relevance"] is not None:
        try:
            value = float(raw["rag_min_relevance"])
        except (TypeError, ValueError):
            return {}, "rag_min_relevance must be a number"
        if not 0 <= value <= 3:
            return {}, "rag_min_relevance must be between 0 and 3"
        clean["rag_min_relevance"] = value
    if "strict_total" in raw:
        clean["strict_total"] = bool(raw["strict_total"])
    for key, allowed in (("instruction_profile", INSTRUCTION_PROFILES), ("simple_reasoning_effort", REASONING_EFFORTS)):
        if key in raw and raw[key] is not None:
            if raw[key] not in allowed:
                return {}, f"{key} must be one of {', '.join(allowed)}"
            clean[key] = raw[key]
    if clean.get("rag_min_chunks", 0) > clean.get("rag_max_chunks", 99):
        return {}, "rag_min_chunks cannot exceed rag_max_chunks"
    if "profiles" in raw:
        profiles = raw["profiles"]
        if not isinstance(profiles, dict):
            return {}, "profiles must be an object"
        out: Dict[str, Dict[str, int]] = {}
        for name, values in profiles.items():
            key = str(name).upper()
            if key not in DEFAULT_PROFILES or not isinstance(values, dict):
                return {}, f"unknown profile {name}"
            row: Dict[str, int] = {}
            for section, value in values.items():
                if section not in DEFAULT_PROFILES[key]:
                    return {}, f"unknown budget section {section}"
                try:
                    number = int(value)
                except (TypeError, ValueError):
                    return {}, f"{key}.{section} must be a number"
                low, high = PROFILE_LIMITS.get(section, (0, 1_000_000))
                if not low <= number <= high:
                    return {}, f"{key}.{section} must be between {low} and {high}"
                row[section] = number
            merged = {**DEFAULT_PROFILES[key], **row}
            if merged["total"] < 500:
                return {}, f"{key}.total must be at least 500"
            if sum(merged[s] for s in SECTIONS) > merged["total"]:
                return {}, f"{key}: the sections add up to more than the total"
            out[key] = row
        clean["profiles"] = out
    return clean, None


class OptimizerConfig:
    def __init__(self):
        self._lock = threading.Lock()
        self._loaded_at = 0.0
        self._overrides: Dict[str, Any] = {}
        self._test_overrides: Optional[Dict[str, Any]] = None

    def _load_overrides(self) -> Dict[str, Any]:
        if self._test_overrides is not None:
            return self._test_overrides
        now = time.monotonic()
        if now - self._loaded_at < RELOAD_SECONDS:
            return self._overrides
        with self._lock:
            if now - self._loaded_at < RELOAD_SECONDS:
                return self._overrides
            try:
                from backend.app.database import SessionLocal
                from backend.app.models.llm_resources import TokenOptimizerSettings
                db = SessionLocal()
                try:
                    row = db.get(TokenOptimizerSettings, 1)
                    self._overrides = json.loads(row.settings) if row and row.settings else {}
                finally:
                    db.close()
            except Exception as exc:  # the DB being away must not stop answers: keep the last known overrides
                logger.debug("Token optimizer settings not reloaded (%s)", type(exc).__name__)
            self._loaded_at = now
            return self._overrides

    def current(self) -> Dict[str, Any]:
        values = env_defaults()
        overrides = self._load_overrides() or {}
        for key, value in overrides.items():
            if key == "profiles":
                for name, row in (value or {}).items():
                    if name in values["profiles"]:
                        values["profiles"][name].update(row)
            elif key in values:
                values[key] = value
        return values

    def invalidate(self) -> None:
        self._loaded_at = 0.0

    def set_for_tests(self, overrides: Optional[Dict[str, Any]]) -> None:
        self._test_overrides = overrides
        self._loaded_at = 0.0


optimizer_config = OptimizerConfig()
