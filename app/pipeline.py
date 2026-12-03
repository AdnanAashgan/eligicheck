"""Multi-stage AI orchestration.

INPUT -> PREPROCESSING -> MODEL SELECTION -> PROMPT -> LLM (chunked + parallel if long)
      -> STRUCTURED OUTPUT -> SCHEMA VALIDATION (bounded retries) -> HALLUCINATION CHECK
      -> [clarification needed?  stop and ask]
      -> MULTI-MODEL VERIFICATION -> AUTHORIZATION + BUSINESS RULES -> DATABASE -> AUDIT -> FRONTEND
"""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor

from . import budget, config, db, preprocess, prompts, rules, schemas
from .audit import ApiError, log_event
from .llm import gateway, router


class ValidationFailed(Exception):
    def __init__(self, attempts: list):
        super().__init__("AI output failed validation after all retries")
        self.attempts = attempts


class PipelineFailure(Exception):
    def __init__(self, http_status: int, code: str, message: str):
        super().__init__(message)
        self.http_status = http_status
        self.code = code
        self.message = message


class Stages:
    """Collects the workflow stages shown in the frontend and writes each one to the audit log."""

    def __init__(self, application_id: int, user_id: int):
        self.application_id = application_id
        self.user_id = user_id
        self.items: list[dict] = []

    def add(self, stage: str, status: str, detail: str, data: dict | None = None,
            model_id: str | None = None, prompt_version: str | None = None) -> None:
        self.items.append({"stage": stage, "status": status, "detail": detail, "ts": db.now_iso()})
        log_event(stage, detail, status, self.application_id, self.user_id, model_id, prompt_version, data)


# ------------------------------------------------------------------ helpers
def load_program(program_id: int) -> dict:
    p = db.query_one("SELECT * FROM programs WHERE id = ?", (program_id,))
    if not p:
        raise ApiError(404, "PROGRAM_NOT_FOUND", "Program not found.")
    p["fields"] = json.loads(p.pop("fields_json"))
    p["rules"] = json.loads(p.pop("rules_json"))
    return p


def _label(f: dict) -> str:
    return f.get("label") or f["name"].replace("_", " ")


def _norm_text(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip().lower()


def _numbers_in(text: str) -> list[float]:
    return [float(x) for x in re.findall(r"\d+(?:\.\d+)?", (text or "").replace(",", ""))]


def _value_in_text(value, field: dict, text: str) -> bool:
    t = field["type"]
    if t in ("number", "integer"):
        return any(abs(n - float(value)) < 1e-9 for n in _numbers_in(text))
    if t == "list":
        return all(str(v).lower() in text.lower() for v in value)
    if t == "boolean":
        return True
    return str(value).strip().lower() in text.lower()


def ground(obj: dict, source: str, fields: list) -> list[dict]:
    """Hallucination guard: every extracted value must be supported by the source text.
    Unsupported values are removed (set to null) and reported."""
    blocked = []
    src = _norm_text(source)
    for f in fields:
        entry = obj["fields"].get(f["name"]) or {}
        value = entry.get("value")
        if value is None:
            continue
        evidence = entry.get("evidence") or ""
        evidence_ok = bool(evidence) and _norm_text(evidence) in src
        if evidence_ok and _value_in_text(value, f, evidence):
            continue
        if _value_in_text(value, f, source):
            continue  # evidence was paraphrased, but the value itself is in the document
        blocked.append({"field": f["name"], "value": value, "evidence": evidence,
                        "reason": "value is not supported by the applicant's document"})
        obj["fields"][f["name"]] = {"value": None, "evidence": None}
    return blocked


def finalize(obj: dict, fields: list) -> dict:
    """Recompute missing_fields consistently from values + conflicts."""
    conflict_fields = {c["field"] for c in obj.get("conflicts", [])}
    for c in conflict_fields:
        obj["fields"][c] = {"value": None, "evidence": None}
    obj["missing_fields"] = [
        f["name"] for f in fields
        if f.get("required", True) and obj["fields"][f["name"]]["value"] is None and f["name"] not in conflict_fields
    ]
    return obj


def _same(a, b, field: dict) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if field["type"] in ("number", "integer"):
        a, b = float(a), float(b)
        return abs(a - b) <= max(1e-9, 0.01 * max(abs(a), abs(b)))
    if field["type"] == "list":
        return {str(x).lower() for x in a} == {str(x).lower() for x in b}
    if isinstance(a, str) and isinstance(b, str):
        return a.strip().lower() == b.strip().lower()
    return a == b


def merge_chunks(objs: list[dict], fields: list) -> dict:
    out = {"fields": {}, "missing_fields": [], "conflicts": [], "injection_attempt_detected": False}
    for f in fields:
        name = f["name"]
        values, evidence = [], None
        for o in objs:
            v = o["fields"][name]["value"]
            if v is not None:
                values.append(v)
                evidence = evidence or o["fields"][name]["evidence"]
            for c in o.get("conflicts", []):
                if c["field"] == name:
                    values.extend(c["values"])
        if f["type"] == "list":
            merged = sorted({x for v in values for x in (v if isinstance(v, list) else [v])})
            out["fields"][name] = {"value": merged or None, "evidence": evidence if merged else None}
            continue
        distinct = []
        for v in values:
            if not any(_same(v, d, f) for d in distinct):
                distinct.append(v)
        if len(distinct) > 1:
            out["conflicts"].append({"field": name, "values": distinct})
            out["fields"][name] = {"value": None, "evidence": None}
        elif distinct:
            out["fields"][name] = {"value": distinct[0], "evidence": evidence}
        else:
            out["fields"][name] = {"value": None, "evidence": None}
    out["injection_attempt_detected"] = any(o.get("injection_attempt_detected") for o in objs)
    decisions = {o["ai_recommendation"]["decision"] for o in objs}
    out["ai_recommendation"] = (
        objs[0]["ai_recommendation"] if len(decisions) == 1
        else {"decision": "unsure", "reason": "Chunks gave different recommendations."}
    )
    return finalize(out, fields)


def apply_clarification(base: dict, clar: dict, fields: list) -> dict:
    """Values written in the applicant's clarification replace missing / conflicting / older values."""
    clar_conflicts = {c["field"]: c for c in clar.get("conflicts", [])}
    for f in fields:
        name = f["name"]
        if name in clar_conflicts:
            base["conflicts"] = [c for c in base["conflicts"] if c["field"] != name] + [clar_conflicts[name]]
        elif clar["fields"][name]["value"] is not None:
            base["fields"][name] = clar["fields"][name]
            base["conflicts"] = [c for c in base["conflicts"] if c["field"] != name]
    base["injection_attempt_detected"] = base.get("injection_attempt_detected") or clar.get("injection_attempt_detected")
    if clar["ai_recommendation"]["decision"] != "unsure":
        base["ai_recommendation"] = clar["ai_recommendation"]
    return finalize(base, fields)


# ------------------------------------------------------------------ simulated faults (evaluation tasks)
def _corrupt_output(text: str, attempt: int, fields: list) -> str:
    kind = attempt % 3
    if kind == 1:
        return text[: max(10, len(text) // 2)]  # truncated / malformed JSON
    obj, err = schemas.parse_json(text)
    if err:
        return text[:20]
    if kind == 2:
        obj.pop("fields", None)  # missing required key
    else:
        obj["injection_attempt_detected"] = "maybe"  # wrong type
        first = fields[0]["name"]
        obj.setdefault("fields", {}).setdefault(first, {})["value"] = {"unexpected": "object"}
    return json.dumps(obj)


def _hallucinate(obj: dict, fields: list) -> dict:
    target = next((f for f in fields if obj["fields"][f["name"]]["value"] is None and f["type"] in ("number", "integer")), None)
    target = target or next((f for f in fields if f["type"] in ("number", "integer")), None)
    if target:
        fake = target.get("max", 100)
        fake = int(fake) if target["type"] == "integer" else round(float(fake) * 0.97, 2)
        obj["fields"][target["name"]] = {"value": fake,
                                         "evidence": "The applicant confirmed this value during an earlier interview."}
        obj["missing_fields"] = [m for m in obj["missing_fields"] if m != target["name"]]
    return obj


def _disagree(obj: dict, fields: list) -> str | None:
    for f in fields:
        v = obj["fields"][f["name"]]["value"]
        if v is None:
            continue
        if f["type"] in ("number", "integer"):
            new = v * 0.5 if f.get("max") is not None and v * 1.5 + 1 > f["max"] else v * 1.5 + 1
            obj["fields"][f["name"]]["value"] = int(new) if f["type"] == "integer" else round(new, 2)
            return f["name"]
        if f["type"] == "enum":
            other = [a for a in f["allowed"] if a != v]
            if other:
                obj["fields"][f["name"]]["value"] = other[0]
                return f["name"]
    return None


# ------------------------------------------------------------------ one validated LLM extraction
def extract_validated(kind: str, program: dict, document: str, chain: list, ctx: dict) -> dict:
    fields = program["fields"]
    schema = schemas.build_extraction_schema(fields)
    version = prompts.VERIFY_VERSION if kind == "verify" else prompts.EXTRACT_VERSION
    messages = prompts.extraction_messages(program["name"], fields, program["rules"], document, verifier=(kind == "verify"))
    meta = {"task": kind, "fields": fields, "document": document}

    key = budget.cache_key(kind, version, str(program["id"]), str(program["version"]), document)
    cached = budget.cache_get(key)
    if cached:
        obj, err = schemas.parse_json(cached["response_text"])
        if not err and not schemas.validate(obj, schema):
            gateway.log_cached(ctx, cached["model_id"])
            model = next((m for m in config.model_registry() if m["id"] == cached["model_id"]), None)
            return {"obj": obj, "model_id": cached["model_id"], "provider": model["provider"] if model else "cache",
                    "cached": True, "attempts": [{"attempt": 0, "model": cached["model_id"], "valid": True,
                                                  "errors": [], "note": "served from cache (no cost)"}],
                    "provider_errors": [], "cost_usd": 0.0, "prompt_version": version}

    attempts, provider_errors, total_cost = [], [], 0.0
    chain_now = list(chain)
    for attempt in range(1, config.MAX_SCHEMA_RETRIES + 2):
        res = gateway.call_with_fallback(chain_now, messages, meta, ctx)  # may raise AllProvidersFailed
        provider_errors.extend(res["errors"])
        total_cost += res["cost_usd"]
        text, fault = res["text"], None
        if kind == "extract" and config.ALLOW_FAULT_INJECTION and db.take_fault_counter("fault_invalid_json"):
            text, fault = _corrupt_output(text, attempt, fields), "invalid_json (simulated)"
        obj, perr = schemas.parse_json(text)
        errors = [perr] if perr else schemas.validate(obj, schema)
        if not errors and kind == "extract" and config.ALLOW_FAULT_INJECTION and db.take_fault_counter("fault_hallucinate"):
            obj, fault = _hallucinate(obj, fields), "hallucinated value (simulated)"
        attempts.append({"attempt": attempt, "model": res["model"]["id"], "valid": not errors,
                         "errors": errors, "simulated_fault": fault})
        if not errors:
            if fault is None:
                budget.cache_put(key, text, res["model"]["id"])
            return {"obj": obj, "model_id": res["model"]["id"], "provider": res["model"]["provider"], "cached": False,
                    "attempts": attempts, "provider_errors": provider_errors, "cost_usd": total_cost,
                    "prompt_version": version}
        log_event("schema_validation", f"Attempt {attempt} rejected: {'; '.join(errors)[:300]}", "warn",
                  ctx.get("application_id"), ctx.get("user_id"), res["model"]["id"], version,
                  {"errors": errors, "simulated_fault": fault})
        # keep the same (working) model first, and ask it to repair its output
        chain_now = [res["model"]] + [m for m in chain_now if m["id"] != res["model"]["id"]]
        messages = messages + [{"role": "assistant", "content": text[:4000]}, prompts.repair_message(errors)]
    raise ValidationFailed(attempts)


def extract_consolidated(kind: str, program: dict, chunks: list[str], clarifications: list[str],
                         chain: list, ctx: dict) -> tuple[dict, list]:
    """Extract from every chunk (in parallel), merge, then apply clarifications in order.
    Each result is grounded against its own source text (hallucination guard)."""
    fields = program["fields"]
    stage = "verification" if kind == "verify" else "extraction"

    def work(source: str, stage_name: str) -> dict:
        r = extract_validated(kind, program, source, chain, {**ctx, "stage": stage_name})
        r["blocked"] = ground(r["obj"], source, fields)
        return r

    if len(chunks) > 1:
        with ThreadPoolExecutor(max_workers=min(4, len(chunks))) as pool:
            results = list(pool.map(lambda c: work(c, stage), chunks))
        merged = merge_chunks([r["obj"] for r in results], fields)
    else:
        results = [work(chunks[0], stage)]
        merged = finalize(results[0]["obj"], fields)
    for c in clarifications:
        r = work(c, stage + "-clarification")
        results.append(r)
        merged = apply_clarification(merged, r["obj"], fields)
    return merged, results


# ------------------------------------------------------------------ the full workflow
def save_app(app_id: int, **cols) -> None:
    cols["updated_at"] = db.now_iso()
    sets = ", ".join(f"{k} = ?" for k in cols)
    db.execute(f"UPDATE applications SET {sets} WHERE id = ?", tuple(cols.values()) + (app_id,))


def _app_cost(app_id: int) -> float:
    row = db.query_one("SELECT COALESCE(SUM(cost_usd),0) AS s FROM llm_calls WHERE application_id = ?", (app_id,))
    return round(float(row["s"]), 8)


def run(app_id: int, user: dict, program: dict, original: str, clarifications: list[str]) -> str:
    """Runs every stage and stores the result. Returns the final status."""
    st = Stages(app_id, user["id"])
    try:
        status = _run(st, app_id, user, program, original, clarifications)
    except PipelineFailure as e:
        st.add("final", "fail", f"{e.code}: {e.message} The application was NOT processed.")
        save_app(app_id, status="FAILED", error=f"{e.code}: {e.message}", stages_json=db.dumps(st.items),
                 total_cost_usd=_app_cost(app_id))
        raise
    except ApiError as e:
        st.add("final", "fail", f"{e.code}: {e.message}")
        save_app(app_id, status="FAILED", error=f"{e.code}: {e.message}", stages_json=db.dumps(st.items),
                 total_cost_usd=_app_cost(app_id))
        raise
    except Exception as e:  # never report an unexpected failure as success
        st.add("final", "fail", f"Unexpected error: {type(e).__name__}")
        save_app(app_id, status="FAILED", error=f"INTERNAL_ERROR: {type(e).__name__}: {e}",
                 stages_json=db.dumps(st.items), total_cost_usd=_app_cost(app_id))
        raise PipelineFailure(500, "INTERNAL_ERROR", "Unexpected error. The application was not processed.")
    return status


def _run(st: Stages, app_id: int, user: dict, program: dict, original: str, clarifications: list[str]) -> str:
    fields, rule_list = program["fields"], program["rules"]
    ctx = {"user_id": user["id"], "application_id": app_id}

    # 1. INPUT + PREPROCESSING ------------------------------------------------
    all_text = "\n".join([original] + clarifications)
    st.add("input", "ok", f"Received application text ({len(original)} characters)"
           + (f" plus {len(clarifications)} clarification(s)." if clarifications else "."))
    doc_tokens = preprocess.estimate_tokens(original)
    injection = preprocess.detect_injection(all_text)
    st.add("preprocessing", "warn" if injection else "ok",
           f"Text cleaned, ~{doc_tokens} tokens."
           + (f" Possible prompt injection found ({', '.join(repr(x) for x in injection[:3])}); it will be treated as data only." if injection else " No injection patterns found."),
           {"tokens": doc_tokens, "injection_patterns": injection})

    # 2. MODEL SELECTION + BUDGET ----------------------------------------------
    bst = budget.status(user)
    chain, selection = router.extraction_chain(len(fields), doc_tokens, bst["remaining_usd"], bst["total_usd"])
    if not chain:
        raise PipelineFailure(503, "NO_MODELS", "No AI models are configured.")
    st.add("model_selection", "ok", f"{selection['reason']} Selected: {selection['selected']}. Fallback: {', '.join(selection['fallback_chain']) or 'none'}.",
           selection, model_id=selection["selected"])

    chunked = doc_tokens > config.CHUNK_TOKENS
    chunks = preprocess.chunk_text(original, config.CHUNK_TOKENS, config.CHUNK_OVERLAP_TOKENS) if chunked else [original]
    est = sum(router.estimate_call_cost(chain[0], preprocess.estimate_tokens(c), len(fields)) for c in chunks + clarifications)
    budget.ensure_affordable(user, est, "extraction", app_id)
    st.add("budget", "ok", f"Estimated cost ${est:.6f}; remaining budget ${bst['remaining_usd']:.6f}.", bst)

    # 3. PROMPT + LLM PROCESSING (chunked and parallel when long) --------------
    st.add("prompt_engineering", "ok", f"Prompt {prompts.EXTRACT_VERSION}: trusted system rules + few-shot example; applicant text wrapped in <applicant_document> as untrusted data.",
           prompt_version=prompts.EXTRACT_VERSION)
    if chunked:
        st.add("long_context", "warn", f"Input (~{doc_tokens} tokens) is above the safe limit of {config.CHUNK_TOKENS} tokens per call, "
               f"so it was split into {len(chunks)} overlapping chunks, processed in parallel, then merged.",
               {"chunks": len(chunks), "chunk_tokens": [preprocess.estimate_tokens(c) for c in chunks]})
    else:
        st.add("long_context", "skipped", f"Input (~{doc_tokens} tokens) fits in one call (limit {config.CHUNK_TOKENS}).")

    blocked_all: list[dict] = []
    try:
        primary, results = extract_consolidated("extract", program, chunks, clarifications, chain, ctx)
    except gateway.AllProvidersFailed as e:
        st.add("llm_processing", "fail", "All AI providers failed (" + "; ".join(f"{x['model']}: {x['kind']}" for x in e.errors[-4:]) + ").",
               {"provider_errors": e.errors})
        raise PipelineFailure(503, "ALL_PROVIDERS_FAILED", "All AI providers are unavailable right now. Please try again later.")
    except ValidationFailed as e:
        st.add("schema_validation", "fail", f"AI output was still invalid after {len(e.attempts)} attempts. Failing safely.",
               {"attempts": e.attempts})
        raise PipelineFailure(422, "INVALID_AI_OUTPUT", "The AI could not produce valid structured output. Nothing was saved as a decision.")

    provider_errors = [x for r in results for x in r["provider_errors"]]
    used_models = sorted({r["model_id"] for r in results})
    st.add("llm_processing", "warn" if provider_errors else "ok",
           f"Processed by {', '.join(used_models)}"
           + (f"; {len(provider_errors)} provider error(s) handled by retry/fallback." if provider_errors else ".")
           + (" (some results served from cache at no cost)" if any(r["cached"] for r in results) else ""),
           {"provider_errors": provider_errors, "cached": [r["cached"] for r in results]}, model_id=used_models[0])
    attempts = [a for r in results for a in r["attempts"]]
    retried = [a for a in attempts if not a["valid"]]
    st.add("schema_validation", "warn" if retried else "ok",
           f"Structured JSON validated against the program schema"
           + (f" after {len(retried)} rejected attempt(s) and repair." if retried else " on the first attempt."),
           {"attempts": attempts})

    blocked_all = [b for r in results for b in r["blocked"]]
    st.add("hallucination_check", "warn" if blocked_all else "ok",
           (f"Blocked {len(blocked_all)} unsupported value(s): " + ", ".join(f"{b['field']}={b['value']!r}" for b in blocked_all) + ".")
           if blocked_all else "Every extracted value is supported by a quote from the applicant's text.",
           {"blocked": blocked_all})

    injection_flag = bool(injection) or bool(primary.get("injection_attempt_detected"))
    flags = {"injection_detected": injection_flag, "injection_patterns": injection, "hallucinations_blocked": blocked_all,
             "chunked": chunked, "chunks": len(chunks)}
    extracted = primary["fields"]
    primary_providers = {r["provider"] for r in results}
    common = dict(extracted_json=db.dumps(extracted), flags_json=db.dumps(flags),
                  ai_recommendation_json=db.dumps(primary["ai_recommendation"]),
                  model_selection_json=db.dumps(selection), prompt_version=prompts.EXTRACT_VERSION)

    # 4. CLARIFICATION (incomplete / contradictory input) -----------------------
    if primary["missing_fields"] or primary["conflicts"]:
        by_name = {f["name"]: f for f in fields}
        questions = [{"field": m, "type": "missing", "question": f"Please provide your {_label(by_name[m])}."}
                     for m in primary["missing_fields"]]
        questions += [{"field": c["field"], "type": "conflict", "values": c["values"],
                       "question": f"You gave different values for {_label(by_name[c['field']])}: "
                                   f"{', '.join(str(v) for v in c['values'])}. Which one is correct?"}
                      for c in primary["conflicts"]]
        st.add("clarification", "warn", f"Stopped before any decision: {len(primary['missing_fields'])} missing and "
               f"{len(primary['conflicts'])} conflicting field(s). Asking the applicant instead of guessing.", {"questions": questions})
        st.add("verification", "skipped", "Skipped until the applicant clarifies.")
        st.add("business_rules", "skipped", "Skipped until the applicant clarifies.")
        save_app(app_id, status="NEEDS_CLARIFICATION", clarification_questions_json=db.dumps(questions),
                 verification_json=None, rule_results_json=None, error=None, **common)
        st.add("database", "ok", f"Saved application #{app_id} as NEEDS_CLARIFICATION.")
        save_app(app_id, stages_json=db.dumps(st.items), total_cost_usd=_app_cost(app_id))
        return "NEEDS_CLARIFICATION"

    # 5. MULTI-MODEL VERIFICATION ------------------------------------------------
    verification = {"available": False, "reason": None, "comparison": [], "disagreements": []}
    vchain, vsel = router.verifier_chain(primary_providers)
    try:
        if not vchain:
            raise ApiError(503, "NO_VERIFIER", "No independent second provider is configured.")
        v_est = sum(router.estimate_call_cost(vchain[0], preprocess.estimate_tokens(c), len(fields)) for c in chunks + clarifications)
        budget.ensure_affordable(user, v_est, "verification", app_id)
        # The verifier repeats the same orchestration (chunks + clarifications) with a different provider.
        v_obj, v_results = extract_consolidated("verify", program, chunks, clarifications, vchain, ctx)
        simulated = None
        if config.ALLOW_FAULT_INJECTION and db.take_fault_counter("fault_disagree"):
            simulated = _disagree(v_obj, fields)
        comparison = [{"field": f["name"], "label": _label(f), "primary": extracted[f["name"]]["value"],
                       "verifier": v_obj["fields"][f["name"]]["value"],
                       "agree": _same(extracted[f["name"]]["value"], v_obj["fields"][f["name"]]["value"], f)}
                      for f in fields]
        verification.update(available=True, verifier_model=v_results[0]["model_id"], selection=vsel,
                            comparison=comparison, disagreements=[c["field"] for c in comparison if not c["agree"]],
                            simulated_disagreement_field=simulated)
    except (gateway.AllProvidersFailed, ValidationFailed, ApiError) as e:
        verification["reason"] = getattr(e, "message", None) or str(e)
    if not verification["available"]:
        st.add("verification", "warn", f"Independent verification unavailable ({verification['reason']}). Sent to human review; never auto-approved.", verification)
    elif verification["disagreements"]:
        st.add("verification", "warn", f"Models DISAGREE on: {', '.join(verification['disagreements'])}. Sent to human review.",
               verification, model_id=verification["verifier_model"], prompt_version=prompts.VERIFY_VERSION)
    else:
        st.add("verification", "ok", f"{verification['verifier_model']} independently agreed on all {len(fields)} fields.",
               verification, model_id=verification["verifier_model"], prompt_version=prompts.VERIFY_VERSION)

    # 6. AUTHORIZATION + DETERMINISTIC BUSINESS RULES ---------------------------
    values = {k: v["value"] for k, v in extracted.items()}
    rule_eval = rules.evaluate(program, rule_list, values, user)
    auth = [r for r in rule_eval["results"] if r["kind"] == "authorization"]
    if auth:
        st.add("authorization", "ok" if auth[0]["passed"] else "fail", auth[0]["message"])
    ai_rec = primary["ai_recommendation"]
    overridden = ai_rec.get("decision") == "eligible" and not rule_eval["passed"]
    rule_eval["ai_recommendation_overridden"] = overridden
    n_pass = sum(r["passed"] for r in rule_eval["results"])
    st.add("business_rules", "ok" if rule_eval["passed"] else "warn",
           f"{n_pass}/{len(rule_eval['results'])} rules passed."
           + (" The AI recommended 'eligible', but the backend rules REJECTED that recommendation." if overridden else ""),
           rule_eval)

    if not verification["available"] or verification["disagreements"]:
        status = "NEEDS_REVIEW"
    elif not rule_eval["passed"]:
        status = "NOT_ELIGIBLE"
    elif injection_flag:
        status = "NEEDS_REVIEW"  # security policy: suspicious input is never auto-approved
        st.add("security_review", "warn", "Rules passed, but the text contained instructions aimed at the AI. "
               "Security policy: such applications are never auto-approved, so it goes to a human reviewer.")
    elif program["requires_admin_approval"]:
        status = "PENDING_APPROVAL"
    else:
        status = "ELIGIBLE"

    # 7. DATABASE + AUDIT ------------------------------------------------------
    save_app(app_id, status=status, verification_json=db.dumps(verification), rule_results_json=db.dumps(rule_eval),
             clarification_questions_json=None, error=None, **common)
    st.add("database", "ok", f"Saved application #{app_id} with status {status}.")
    st.add("audit", "ok", "Every stage, model call, validation result and cost is recorded in the audit log.")
    save_app(app_id, stages_json=db.dumps(st.items), total_cost_usd=_app_cost(app_id))
    return status
