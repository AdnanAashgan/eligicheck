"""LLM gateway: the ONLY place that talks to AI providers.

Responsibilities
  * one common interface for OpenAI, Groq (open-weight Llama) and Google Gemini (+ offline mocks)
  * model parameters (temperature, max tokens, top-p)
  * error classification: timeout, rate limit, outage, invalid credentials, network, bad request
  * retries with backoff on the same model, then fallback to the next model in the chain
  * logging every attempt (tokens, cost, latency, errors) to the llm_calls table
  * fault injection for the evaluation tasks (simulated outage / invalid key)
"""
from __future__ import annotations

import logging
import time

import requests

from .. import config, db
from . import mock

log = logging.getLogger("eligicheck.gateway")


class ProviderError(Exception):
    def __init__(self, kind: str, message: str, retryable: bool, retry_after: float | None = None):
        super().__init__(message)
        self.kind = kind  # timeout | rate_limit | outage | auth | network | bad_request | unknown
        self.message = message
        self.retryable = retryable
        self.retry_after = retry_after


class AllProvidersFailed(Exception):
    def __init__(self, errors: list[dict]):
        super().__init__("All model providers failed")
        self.errors = errors


def cost_usd(model: dict, input_tokens: int, output_tokens: int) -> float:
    return round(input_tokens / 1e6 * model["price_in"] + output_tokens / 1e6 * model["price_out"], 8)


def _api_key(provider: str) -> str:
    keys = {"openai": config.OPENAI_API_KEY, "groq": config.GROQ_API_KEY, "gemini": config.GEMINI_API_KEY}
    invalid = {p.strip() for p in db.get_setting("fault_invalid_key").split(",") if p.strip()}
    if config.ALLOW_FAULT_INJECTION and provider in invalid:
        return "sk-invalid-simulated-key"
    return keys[provider]


def _raise_for_status(resp: requests.Response, provider: str) -> None:
    if resp.status_code < 400:
        return
    snippet = resp.text[:200].replace("\n", " ")
    if resp.status_code in (401, 403):
        raise ProviderError("auth", f"{provider}: invalid credentials ({resp.status_code})", retryable=False)
    if resp.status_code == 429:
        ra = resp.headers.get("Retry-After")
        raise ProviderError("rate_limit", f"{provider}: rate limited", True, float(ra) if ra and ra.isdigit() else None)
    if resp.status_code >= 500:
        raise ProviderError("outage", f"{provider}: server error {resp.status_code}", retryable=True)
    raise ProviderError("bad_request", f"{provider}: HTTP {resp.status_code} {snippet}", retryable=False)


def _post(url: str, provider: str, **kwargs) -> dict:
    try:
        resp = requests.post(url, timeout=config.LLM_TIMEOUT_SECONDS, **kwargs)
    except requests.Timeout:
        raise ProviderError("timeout", f"{provider}: request timed out", retryable=True)
    except requests.RequestException as e:
        raise ProviderError("network", f"{provider}: network error {type(e).__name__}", retryable=True)
    _raise_for_status(resp, provider)
    try:
        return resp.json()
    except ValueError:
        raise ProviderError("bad_request", f"{provider}: response was not JSON", retryable=True)


def _openai_compatible(model: dict, messages: list, base_url: str) -> dict:
    data = _post(
        f"{base_url.rstrip('/')}/chat/completions",
        model["provider"],
        headers={"Authorization": f"Bearer {_api_key(model['provider'])}"},
        json={
            "model": model["model"],
            "messages": messages,
            "temperature": config.TEMPERATURE,
            "top_p": config.TOP_P,
            "max_tokens": config.MAX_OUTPUT_TOKENS,
            "response_format": {"type": "json_object"},
        },
    )
    try:
        text = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        raise ProviderError("bad_request", f"{model['provider']}: unexpected response shape", retryable=True)
    usage = data.get("usage") or {}
    return {"text": text, "input_tokens": usage.get("prompt_tokens"), "output_tokens": usage.get("completion_tokens")}


def _gemini(model: dict, messages: list) -> dict:
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    contents = [
        {"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
        for m in messages
        if m["role"] != "system"
    ]
    data = _post(
        f"{config.GEMINI_BASE_URL.rstrip('/')}/models/{model['model']}:generateContent",
        "gemini",
        headers={"x-goog-api-key": _api_key("gemini")},  # key in header, never in the URL
        json={
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": contents,
            "generationConfig": {
                "temperature": config.TEMPERATURE,
                "topP": config.TOP_P,
                "maxOutputTokens": config.MAX_OUTPUT_TOKENS,
                "responseMimeType": "application/json",
            },
        },
    )
    try:
        text = "".join(p.get("text", "") for p in data["candidates"][0]["content"]["parts"])
    except (KeyError, IndexError, TypeError):
        raise ProviderError("bad_request", "gemini: unexpected response shape (possibly blocked)", retryable=True)
    usage = data.get("usageMetadata") or {}
    return {"text": text, "input_tokens": usage.get("promptTokenCount"), "output_tokens": usage.get("candidatesTokenCount")}


def _single_call(model: dict, messages: list, meta: dict) -> dict:
    provider = model["provider"]
    if config.ALLOW_FAULT_INJECTION:
        down = {p.strip() for p in db.get_setting("fault_provider_down").split(",") if p.strip()}
        if provider in down:
            raise ProviderError("outage", f"{provider}: provider unavailable (simulated outage)", retryable=True)
    if model["backend"] == "mock":
        invalid = {p.strip() for p in db.get_setting("fault_invalid_key").split(",") if p.strip()}
        if config.ALLOW_FAULT_INJECTION and provider in invalid:
            raise ProviderError("auth", f"{provider}: invalid credentials (401, simulated)", retryable=False)
        return mock.complete(model, messages, meta)
    if provider == "openai":
        return _openai_compatible(model, messages, config.OPENAI_BASE_URL)
    if provider == "groq":
        return _openai_compatible(model, messages, config.GROQ_BASE_URL)
    if provider == "gemini":
        return _gemini(model, messages)
    raise ProviderError("bad_request", f"unknown provider {provider}", retryable=False)


def _log_call(ctx: dict, model: dict, attempt: int, status: str, latency_ms: int, in_tok=0, out_tok=0,
              cost=0.0, error: ProviderError | None = None) -> None:
    db.execute(
        "INSERT INTO llm_calls(ts, user_id, application_id, stage, model_id, provider, attempt, status, error_type, "
        "error_message, latency_ms, input_tokens, output_tokens, cost_usd) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            db.now_iso(), ctx.get("user_id"), ctx.get("application_id"), ctx.get("stage"), model["id"],
            model["provider"], attempt, status, error.kind if error else None, error.message if error else None,
            latency_ms, in_tok, out_tok, cost,
        ),
    )


def log_cached(ctx: dict, model_id: str) -> None:
    db.execute(
        "INSERT INTO llm_calls(ts, user_id, application_id, stage, model_id, provider, attempt, status, latency_ms) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (db.now_iso(), ctx.get("user_id"), ctx.get("application_id"), ctx.get("stage"), model_id, "cache", 0, "cached", 0),
    )


def call_with_fallback(chain: list[dict], messages: list, meta: dict, ctx: dict) -> dict:
    """Try each model in the chain. Retries retryable errors on the same model, then falls back.
    Returns {text, model, input_tokens, output_tokens, cost_usd, latency_ms, errors}.
    Raises AllProvidersFailed if no model succeeds (controlled failure)."""
    errors: list[dict] = []
    for model in chain:
        for attempt in range(1, config.MAX_PROVIDER_RETRIES + 2):
            started = time.time()
            try:
                result = _single_call(model, messages, meta)
            except ProviderError as e:
                latency = int((time.time() - started) * 1000)
                _log_call(ctx, model, attempt, "error", latency, error=e)
                errors.append({"model": model["id"], "provider": model["provider"], "attempt": attempt,
                               "kind": e.kind, "message": e.message})
                log.warning("LLM error model=%s attempt=%s kind=%s", model["id"], attempt, e.kind)
                if e.retryable and attempt <= config.MAX_PROVIDER_RETRIES:
                    wait = e.retry_after if e.retry_after else 0.3 * (2 ** (attempt - 1))
                    time.sleep(min(wait, 4.0))
                    continue
                break  # non-retryable or retries used up -> next model
            latency = int((time.time() - started) * 1000)
            prompt_chars = sum(len(m["content"]) for m in messages)
            in_tok = result.get("input_tokens") or max(1, prompt_chars // 4)
            out_tok = result.get("output_tokens") or max(1, len(result.get("text") or "") // 4)
            cost = cost_usd(model, in_tok, out_tok)
            _log_call(ctx, model, attempt, "ok", latency, in_tok, out_tok, cost)
            return {
                "text": result["text"],
                "model": model,
                "input_tokens": in_tok,
                "output_tokens": out_tok,
                "cost_usd": cost,
                "latency_ms": latency,
                "errors": errors,
            }
    raise AllProvidersFailed(errors)
