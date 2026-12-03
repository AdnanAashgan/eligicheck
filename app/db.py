"""SQLite database: schema, connection helpers and settings."""
from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('applicant', 'admin')),
    full_name TEXT,
    external_id TEXT,                 -- roll number / employee id used for identity checks
    budget_usd REAL NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS programs (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    description TEXT,
    fields_json TEXT NOT NULL,        -- what the AI must extract
    rules_json TEXT NOT NULL,         -- deterministic eligibility rules
    identity_field TEXT,              -- extracted field that must match the user's external_id
    requires_admin_approval INTEGER NOT NULL DEFAULT 0,
    max_approvals INTEGER,            -- limited seats / slots
    deadline TEXT,                    -- ISO date, applications refused after it
    is_open INTEGER NOT NULL DEFAULT 1,
    version INTEGER NOT NULL DEFAULT 1,
    created_by INTEGER REFERENCES users(id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS applications (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    program_id INTEGER NOT NULL REFERENCES programs(id),
    idempotency_key TEXT,
    status TEXT NOT NULL,
    input_text TEXT NOT NULL,
    clarifications_json TEXT NOT NULL DEFAULT '[]',
    extracted_json TEXT,
    verification_json TEXT,
    rule_results_json TEXT,
    stages_json TEXT,
    clarification_questions_json TEXT,
    ai_recommendation_json TEXT,
    flags_json TEXT,
    model_selection_json TEXT,
    prompt_version TEXT,
    error TEXT,
    total_cost_usd REAL NOT NULL DEFAULT 0,
    decided_by INTEGER REFERENCES users(id),
    decision_note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (user_id, idempotency_key)
);

-- Database-level duplicate guard: one active application per user per program.
CREATE UNIQUE INDEX IF NOT EXISTS one_active_application
    ON applications (user_id, program_id) WHERE status != 'FAILED';

CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    user_id INTEGER,
    application_id INTEGER,
    stage TEXT,
    model_id TEXT,
    provider TEXT,
    attempt INTEGER,
    status TEXT NOT NULL,             -- ok / error / cached
    error_type TEXT,
    error_message TEXT,
    latency_ms INTEGER,
    input_tokens INTEGER DEFAULT 0,
    output_tokens INTEGER DEFAULT 0,
    cost_usd REAL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    application_id INTEGER,
    user_id INTEGER,
    stage TEXT NOT NULL,
    event TEXT NOT NULL,
    status TEXT NOT NULL,
    model_id TEXT,
    prompt_version TEXT,
    details_json TEXT
);

CREATE TABLE IF NOT EXISTS ai_cache (
    cache_key TEXT PRIMARY KEY,
    response_text TEXT NOT NULL,
    model_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

DEFAULT_SETTINGS = {
    "project_budget_usd": str(config.DEFAULT_PROJECT_BUDGET_USD),
    "preferred_model": "",            # "" = automatic routing, or a model id (e.g. "groq-oss") chosen by the admin
    "fault_provider_down": "",        # comma separated providers, e.g. "groq,openai"
    "fault_invalid_key": "",          # comma separated providers that get a wrong API key
    "fault_invalid_json": "0",        # next N extraction outputs are corrupted
    "fault_disagree": "0",            # next N verifier outputs are changed
    "fault_hallucinate": "0",         # next N extraction outputs contain an invented value
}


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect():
    conn = sqlite3.connect(config.DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def query(sql: str, params: tuple = ()) -> list[dict]:
    with connect() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def query_one(sql: str, params: tuple = ()) -> dict | None:
    rows = query(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params: tuple = ()) -> sqlite3.Cursor:
    with connect() as conn:
        cur = conn.execute(sql, params)
        return cur


def init_db() -> None:
    with connect() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        for key, value in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (key, value))


def get_setting(key: str) -> str:
    row = query_one("SELECT value FROM settings WHERE key = ?", (key,))
    return row["value"] if row else DEFAULT_SETTINGS.get(key, "")


def set_setting(key: str, value: str) -> None:
    execute(
        "INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def take_fault_counter(key: str) -> bool:
    """Atomically use one unit of a fault counter. Returns True if a fault should be applied."""
    with connect() as conn:
        cur = conn.execute(
            "UPDATE settings SET value = CAST(value AS INTEGER) - 1 "
            "WHERE key = ? AND CAST(value AS INTEGER) > 0",
            (key,),
        )
        return cur.rowcount == 1


def loads(value: str | None, default=None):
    if value is None:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def dumps(value) -> str:
    return json.dumps(value, ensure_ascii=False)
