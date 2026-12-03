"""Model selection: decides which model handles a task, and records WHY.

Signals used:
  * task complexity  -> number of fields to extract + length of the document
  * context needed   -> the model's safe context size must fit the prompt
  * quality          -> verification prefers a different, higher-quality provider
  * cost / budget    -> when the remaining budget is low, the cheapest capable model is preferred
  * availability     -> the rest of the list becomes the fallback chain
"""
from __future__ import annotations

from .. import config, db
from .gateway import cost_usd

PROMPT_OVERHEAD_TOKENS = 1100  # system prompt + few-shot example + field list (approx.)


def expected_output_tokens(n_fields: int) -> int:
    return 120 + 45 * n_fields


def estimate_call_cost(model: dict, doc_tokens: int, n_fields: int) -> float:
    return cost_usd(model, doc_tokens + PROMPT_OVERHEAD_TOKENS + 25 * n_fields, expected_output_tokens(n_fields))


def extraction_chain(n_fields: int, doc_tokens: int, budget_remaining: float, budget_total: float) -> tuple[list, dict]:
    models = config.model_registry()
    needed = min(doc_tokens, config.CHUNK_TOKENS) + PROMPT_OVERHEAD_TOKENS
    capable = [m for m in models if m["safe_context_tokens"] >= needed] or models

    complexity = n_fields + (3 if doc_tokens > 800 else 0)
    low_budget = budget_total > 0 and budget_remaining / budget_total < config.LOW_BUDGET_FRACTION

    if low_budget:
        ordered = sorted(capable, key=lambda m: m["price_in"] + m["price_out"])
        why = f"Budget is low (${budget_remaining:.5f} left), so the cheapest capable model is used first."
    elif complexity >= 8:
        ordered = sorted(capable, key=lambda m: -m["quality_rank"])
        why = f"Complex task (complexity score {complexity}: {n_fields} fields, ~{doc_tokens} tokens), so the highest-quality model is used first."
    else:
        ordered = sorted(capable, key=lambda m: (m["typical_latency_ms"], m["price_in"]))
        why = f"Simple task (complexity score {complexity}), so the fastest and cheapest model is used first."

    # Manual switch: the admin can pin a model in the Simulator tab. The others stay as fallbacks.
    preferred = db.get_setting("preferred_model").strip()
    if preferred and preferred != "auto":
        chosen = [m for m in ordered if m["id"] == preferred]
        if chosen:
            ordered = chosen + [m for m in ordered if m["id"] != preferred]
            why = f"Admin switched the model manually to {preferred}. Automatic routing would have said: {why}"
        else:
            why = f"Admin chose {preferred}, but it is not available (no API key?). Using automatic routing: {why}"

    return ordered, {
        "task": "extraction",
        "selected": ordered[0]["id"] if ordered else None,
        "fallback_chain": [m["id"] for m in ordered[1:]],
        "reason": why,
        "complexity_score": complexity,
        "doc_tokens": doc_tokens,
        "estimated_cost_usd": round(estimate_call_cost(ordered[0], min(doc_tokens, config.CHUNK_TOKENS), n_fields), 8) if ordered else 0,
    }


def verifier_chain(exclude_providers: set) -> tuple[list, dict]:
    """The verifier must be an INDEPENDENT model: a different provider from the extractor."""
    models = [m for m in config.model_registry() if m["provider"] not in exclude_providers]
    ordered = sorted(models, key=lambda m: -m["quality_rank"])
    return ordered, {
        "task": "verification",
        "selected": ordered[0]["id"] if ordered else None,
        "fallback_chain": [m["id"] for m in ordered[1:]],
        "reason": f"Independent check: a different provider than {', '.join(sorted(exclude_providers))}, highest quality first.",
    }


def cheapest_chain() -> list:
    return sorted(config.model_registry(), key=lambda m: m["price_in"] + m["price_out"])
