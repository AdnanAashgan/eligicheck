"""Central configuration. Every value can be changed with an environment variable (.env file).

API keys are read ONLY here, on the backend. They are never sent to the frontend.
"""
from __future__ import annotations

import os

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # python-dotenv is optional
    pass


def _env(key: str, default: str) -> str:
    return os.getenv(key, default)


def _float(key: str, default: float) -> float:
    try:
        return float(os.getenv(key, default))
    except ValueError:
        return default


def _int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, default))
    except ValueError:
        return default


# ---------- General ----------
DB_PATH = _env("DB_PATH", "eligicheck.db")
ADMIN_USERNAME = _env("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD = _env("ADMIN_PASSWORD", "admin123")
SESSION_HOURS = _int("SESSION_HOURS", 12)
SEED_DEMO_DATA = _env("SEED_DEMO_DATA", "1") == "1"
# Fault injection lets the admin simulate outages / bad JSON / disagreement for the 10 evaluation tasks.
ALLOW_FAULT_INJECTION = _env("ALLOW_FAULT_INJECTION", "1") == "1"

# ---------- AI mode ----------
# live = real providers only, mock = offline test doubles, auto = live if at least 2 providers have keys
AI_MODE = _env("AI_MODE", "auto").lower()

OPENAI_API_KEY = _env("OPENAI_API_KEY", "")
OPENAI_BASE_URL = _env("OPENAI_BASE_URL", "https://api.openai.com/v1")
OPENAI_MODEL = _env("OPENAI_MODEL", "gpt-4o-mini")

GROQ_API_KEY = _env("GROQ_API_KEY", "")
GROQ_BASE_URL = _env("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
GROQ_MODEL = _env("GROQ_MODEL", "openai/gpt-oss-20b")  # open-weight model (gpt-oss)

GEMINI_API_KEY = _env("GEMINI_API_KEY", "")
GEMINI_BASE_URL = _env("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta")
GEMINI_MODEL = _env("GEMINI_MODEL", "gemini-3.5-flash-lite")

# ---------- Model parameters ----------
TEMPERATURE = _float("LLM_TEMPERATURE", 0.0)  # 0 = most deterministic, best for extraction
TOP_P = _float("LLM_TOP_P", 1.0)
MAX_OUTPUT_TOKENS = _int("LLM_MAX_OUTPUT_TOKENS", 1200)
LLM_TIMEOUT_SECONDS = _float("LLM_TIMEOUT_SECONDS", 30)
MAX_PROVIDER_RETRIES = _int("MAX_PROVIDER_RETRIES", 2)  # retries on the SAME model for timeouts / 429 / 5xx
MAX_SCHEMA_RETRIES = _int("MAX_SCHEMA_RETRIES", 2)  # retries when the JSON output is invalid

# ---------- Long input ----------
# Safe processing limit per LLM call. Kept deliberately low so chunking can be demonstrated.
CHUNK_TOKENS = _int("CHUNK_TOKENS", 1500)
CHUNK_OVERLAP_TOKENS = _int("CHUNK_OVERLAP_TOKENS", 80)
MAX_INPUT_TOKENS = _int("MAX_INPUT_TOKENS", 40000)  # hard cap: bigger inputs are refused

# ---------- Budget (US dollars) ----------
DEFAULT_USER_BUDGET_USD = _float("DEFAULT_USER_BUDGET_USD", 0.05)
DEFAULT_PROJECT_BUDGET_USD = _float("PROJECT_BUDGET_USD", 2.00)
LOW_BUDGET_FRACTION = _float("LOW_BUDGET_FRACTION", 0.30)  # below this, router prefers the cheapest model


def _provider_configured(provider: str) -> bool:
    return bool({"openai": OPENAI_API_KEY, "groq": GROQ_API_KEY, "gemini": GEMINI_API_KEY}[provider])


# Model registry. Prices are USD per 1 million tokens (estimates - check the provider's pricing page
# and update them here). quality_rank: higher = better quality.
_BASE_MODELS = [
    {
        "id": "groq-oss",
        "provider": "groq",
        "model": GROQ_MODEL,
        "tier": "fast",
        "quality_rank": 1,
        "open_weight": True,
        "safe_context_tokens": 6000,
        "price_in": 0.05,
        "price_out": 0.08,
        "typical_latency_ms": 500,
    },
    {
        "id": "openai-mini",
        "provider": "openai",
        "model": OPENAI_MODEL,
        "tier": "balanced",
        "quality_rank": 2,
        "open_weight": False,
        "safe_context_tokens": 30000,
        "price_in": 0.15,
        "price_out": 0.60,
        "typical_latency_ms": 1500,
    },
    {
        "id": "gemini-flash",
        "provider": "gemini",
        "model": GEMINI_MODEL,
        "tier": "strong",
        "quality_rank": 3,
        "open_weight": False,
        "safe_context_tokens": 30000,
        "price_in": 0.30,
        "price_out": 2.50,
        "typical_latency_ms": 1800,
    },
]


def resolve_mode() -> str:
    if AI_MODE in ("live", "mock"):
        return AI_MODE
    configured = sum(_provider_configured(m["provider"]) for m in _BASE_MODELS)
    return "live" if configured >= 2 else "mock"


MODE = resolve_mode()


def model_registry() -> list[dict]:
    """Models the gateway may use right now."""
    models = []
    for m in _BASE_MODELS:
        entry = dict(m)
        if MODE == "mock":
            entry["backend"] = "mock"
            entry["id"] = "mock-" + m["id"]
            entry["model"] = "mock-" + m["model"]
        else:
            if not _provider_configured(m["provider"]):
                continue
            entry["backend"] = "live"
        models.append(entry)
    return models
