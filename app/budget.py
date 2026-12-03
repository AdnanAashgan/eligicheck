"""Token / cost tracking, budgets and response caching."""
from __future__ import annotations

import hashlib

from . import db
from .audit import ApiError, log_event


def user_spent(user_id: int) -> float:
    row = db.query_one("SELECT COALESCE(SUM(cost_usd), 0) AS s FROM llm_calls WHERE user_id = ?", (user_id,))
    return float(row["s"])


def project_spent() -> float:
    row = db.query_one("SELECT COALESCE(SUM(cost_usd), 0) AS s FROM llm_calls")
    return float(row["s"])


def status(user: dict) -> dict:
    """Remaining money is the smaller of the user's budget and the project's budget."""
    fresh = db.query_one("SELECT budget_usd FROM users WHERE id = ?", (user["id"],))
    user_budget = float(fresh["budget_usd"])
    project_budget = float(db.get_setting("project_budget_usd") or 0)
    u_spent, p_spent = user_spent(user["id"]), project_spent()
    user_left, project_left = user_budget - u_spent, project_budget - p_spent
    remaining = min(user_left, project_left)
    total = user_budget if user_left <= project_left else project_budget
    return {
        "user_budget_usd": round(user_budget, 6),
        "user_spent_usd": round(u_spent, 6),
        "project_budget_usd": round(project_budget, 6),
        "project_spent_usd": round(p_spent, 6),
        "remaining_usd": round(max(remaining, 0.0), 8),
        "limiting_budget": "user" if user_left <= project_left else "project",
        "total_usd": total,
    }


def ensure_affordable(user: dict, estimated_cost: float, what: str, application_id: int | None = None) -> dict:
    st = status(user)
    if estimated_cost > st["remaining_usd"]:
        log_event("budget", f"Blocked: {what} needs ~${estimated_cost:.6f}, only ${st['remaining_usd']:.6f} left",
                  "fail", application_id=application_id, user_id=user["id"], details=st)
        raise ApiError(
            402,
            "BUDGET_EXCEEDED",
            f"AI budget exceeded: this request needs about ${estimated_cost:.6f} but only "
            f"${st['remaining_usd']:.6f} is left ({st['limiting_budget']} budget). Nothing was processed.",
            {"budget": st, "estimated_cost_usd": estimated_cost},
        )
    return st


# ------------------------------------------------------------------ cache
def cache_key(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8"))
        h.update(b"\x1f")
    return h.hexdigest()


def cache_get(key: str) -> dict | None:
    return db.query_one("SELECT response_text, model_id FROM ai_cache WHERE cache_key = ?", (key,))


def cache_put(key: str, text: str, model_id: str) -> None:
    db.execute(
        "INSERT OR REPLACE INTO ai_cache(cache_key, response_text, model_id, created_at) VALUES (?,?,?,?)",
        (key, text, model_id, db.now_iso()),
    )
