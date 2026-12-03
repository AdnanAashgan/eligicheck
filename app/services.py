"""Use-case functions called by the API: submit, clarify, admin decision, ask, listings."""
from __future__ import annotations

import json
import sqlite3

from . import budget, config, db, preprocess, prompts, rules, schemas
from .audit import ApiError, log_event
from .llm import gateway, router
from .pipeline import PipelineFailure, load_program, run, save_app

ACTIVE_LOCK_STATUSES = ("NEEDS_CLARIFICATION",)


def serialize_app(app: dict, include_input: bool = True) -> dict:
    program = db.query_one("SELECT name FROM programs WHERE id = ?", (app["program_id"],))
    user = db.query_one("SELECT username, full_name FROM users WHERE id = ?", (app["user_id"],))
    out = {
        "id": app["id"],
        "program_id": app["program_id"],
        "program": program["name"] if program else None,
        "user_id": app["user_id"],
        "username": user["username"] if user else None,
        "status": app["status"],
        "fields": db.loads(app["extracted_json"], {}),
        "verification": db.loads(app["verification_json"]),
        "rule_results": db.loads(app["rule_results_json"]),
        "stages": db.loads(app["stages_json"], []),
        "clarification_questions": db.loads(app["clarification_questions_json"]),
        "ai_recommendation": db.loads(app["ai_recommendation_json"]),
        "flags": db.loads(app["flags_json"], {}),
        "model_selection": db.loads(app["model_selection_json"]),
        "prompt_version": app["prompt_version"],
        "error": app["error"],
        "total_cost_usd": app["total_cost_usd"],
        "decision_note": app["decision_note"],
        "created_at": app["created_at"],
        "updated_at": app["updated_at"],
        "clarifications": db.loads(app["clarifications_json"], []),
    }
    if include_input:
        out["input_text"] = app["input_text"]
    return out


def get_app(app_id: int) -> dict:
    app = db.query_one("SELECT * FROM applications WHERE id = ?", (app_id,))
    if not app:
        raise ApiError(404, "NOT_FOUND", "Application not found.")
    return app


def _clean_and_check(text: str) -> str:
    cleaned = preprocess.clean(text)
    if len(cleaned) < 5:
        raise ApiError(400, "EMPTY_INPUT", "Please describe your application details.")
    tokens = preprocess.estimate_tokens(cleaned)
    if tokens > config.MAX_INPUT_TOKENS:
        raise ApiError(413, "INPUT_TOO_LARGE", f"Input is ~{tokens} tokens; the maximum is {config.MAX_INPUT_TOKENS}. Please shorten it.")
    return cleaned


def _pre_budget_check(user: dict, program: dict, text: str, app_id: int | None = None) -> None:
    """Estimate the cost BEFORE any AI call; refuse early if it cannot be afforded."""
    models = router.cheapest_chain()
    if not models:
        raise ApiError(503, "NO_MODELS", "No AI models are configured.")
    tokens = preprocess.estimate_tokens(text)
    n_chunks = max(1, -(-tokens // config.CHUNK_TOKENS))
    est = router.estimate_call_cost(models[0], min(tokens, config.CHUNK_TOKENS), len(program["fields"])) * n_chunks
    budget.ensure_affordable(user, est, "application processing (cheapest model estimate)", app_id)


def _run_and_respond(app_id: int, user: dict, program: dict, original: str, clarifications: list) -> dict:
    try:
        run(app_id, user, program, original, clarifications)
    except PipelineFailure as e:
        raise ApiError(e.http_status, e.code, e.message, {"application": serialize_app(get_app(app_id))})
    except ApiError as e:
        e.extra["application"] = serialize_app(get_app(app_id))
        raise
    return serialize_app(get_app(app_id))


def submit(user: dict, program_id: int, text: str, idempotency_key: str | None) -> dict:
    if user["role"] != "applicant":
        raise ApiError(403, "FORBIDDEN", "Only applicants can submit applications.")
    program = load_program(program_id)
    ok, msg = rules.program_is_open(program)
    if not ok:
        raise ApiError(422, "PROGRAM_CLOSED", msg)

    if idempotency_key:  # same request sent twice (double click, network retry) -> same result, no reprocessing
        prev = db.query_one("SELECT * FROM applications WHERE user_id = ? AND idempotency_key = ?", (user["id"], idempotency_key))
        if prev:
            log_event("idempotency", "Repeated request detected; returned the existing application without reprocessing.",
                      "warn", prev["id"], user["id"])
            return {**serialize_app(prev), "duplicate_request": True}

    active = db.query_one("SELECT * FROM applications WHERE user_id = ? AND program_id = ? AND status != 'FAILED'",
                          (user["id"], program_id))
    if active:
        log_event("business_rules", "Duplicate application blocked", "fail", active["id"], user["id"])
        if active["status"] in ACTIVE_LOCK_STATUSES:
            raise ApiError(409, "CLARIFICATION_PENDING",
                           f"You already have application #{active['id']} waiting for clarification. Answer its questions instead.",
                           {"application_id": active["id"]})
        raise ApiError(409, "DUPLICATE_APPLICATION",
                       f"You already applied to this program (application #{active['id']}, status {active['status']}). Only one application is allowed.",
                       {"application_id": active["id"]})

    text = _clean_and_check(text)
    _pre_budget_check(user, program, text)

    failed = db.query_one("SELECT id FROM applications WHERE user_id = ? AND program_id = ? AND status = 'FAILED' ORDER BY id DESC",
                          (user["id"], program_id))
    now = db.now_iso()
    try:
        if failed:
            app_id = failed["id"]
            save_app(app_id, status="PROCESSING", input_text=text, clarifications_json="[]", idempotency_key=idempotency_key,
                     error=None)
        else:
            cur = db.execute(
                "INSERT INTO applications(user_id, program_id, idempotency_key, status, input_text, created_at, updated_at) "
                "VALUES (?, ?, ?, 'PROCESSING', ?, ?, ?)",
                (user["id"], program_id, idempotency_key, text, now, now),
            )
            app_id = cur.lastrowid
    except sqlite3.IntegrityError:
        raise ApiError(409, "DUPLICATE_APPLICATION", "A duplicate application was blocked by the database.")
    log_event("input", "Application received", "ok", app_id, user["id"], details={"program_id": program_id})
    return _run_and_respond(app_id, user, program, text, [])


def clarify(user: dict, app_id: int, text: str) -> dict:
    app = get_app(app_id)
    if app["user_id"] != user["id"]:
        raise ApiError(403, "FORBIDDEN", "You can only update your own application.")
    if app["status"] != "NEEDS_CLARIFICATION":
        raise ApiError(409, "INVALID_STATE", f"Application is {app['status']}; it is not waiting for clarification.")
    program = load_program(app["program_id"])
    text = _clean_and_check(text)
    _pre_budget_check(user, program, text, app_id)
    clarifications = db.loads(app["clarifications_json"], []) + [text]
    # atomic state change: prevents two clarifications being processed at the same time
    cur = db.execute("UPDATE applications SET status='PROCESSING', clarifications_json=?, updated_at=? WHERE id=? AND status='NEEDS_CLARIFICATION'",
                     (db.dumps(clarifications), db.now_iso(), app_id))
    if cur.rowcount != 1:
        raise ApiError(409, "INVALID_STATE", "This application is already being processed.")
    log_event("clarification", "Applicant sent clarification", "ok", app_id, user["id"])
    return _run_and_respond(app_id, user, program, app["input_text"], clarifications)


def decide(admin: dict, app_id: int, decision: str, note: str, overrides: dict | None) -> dict:
    """Human approval for high-impact actions. Deterministic rules are re-checked; they cannot be skipped."""
    if decision not in ("approve", "reject"):
        raise ApiError(400, "INVALID_DECISION", "decision must be 'approve' or 'reject'.")
    app = get_app(app_id)
    program = load_program(app["program_id"])
    applicant = db.query_one("SELECT * FROM users WHERE id = ?", (app["user_id"],))
    fields = db.loads(app["extracted_json"], {})
    by_name = {f["name"]: f for f in program["fields"]}

    if decision == "reject":
        allowed = ("NEEDS_REVIEW", "PENDING_APPROVAL", "ELIGIBLE")
        cur = db.execute(
            f"UPDATE applications SET status='REJECTED', decided_by=?, decision_note=?, updated_at=? WHERE id=? AND status IN ({','.join('?'*len(allowed))})",
            (admin["id"], note, db.now_iso(), app_id, *allowed))
        if cur.rowcount != 1:
            raise ApiError(409, "INVALID_STATE", f"Application is {app['status']}; it cannot be rejected now.")
        log_event("human_review", f"Rejected by admin: {note}", "ok", app_id, admin["id"])
        return serialize_app(get_app(app_id))

    for name, value in (overrides or {}).items():
        if name not in by_name:
            raise ApiError(400, "INVALID_OVERRIDE", f"Unknown field '{name}'.")
        errs = schemas.validate_single_value(by_name[name], value)
        if errs:
            raise ApiError(400, "INVALID_OVERRIDE", f"Invalid value for {name}: {errs[0]}")
        fields[name] = {"value": value, "evidence": f"Confirmed by admin {admin['username']}"}

    values = {k: v["value"] for k, v in fields.items()}
    rule_eval = rules.evaluate(program, program["rules"], values, applicant)
    if not rule_eval["passed"]:
        failed = [r["message"] for r in rule_eval["results"] if not r["passed"]]
        log_event("business_rules", "Admin approval blocked by business rules", "fail", app_id, admin["id"], details=rule_eval)
        raise ApiError(422, "RULE_VIOLATION", "Cannot approve: " + "; ".join(failed), {"rule_results": rule_eval})

    allowed = ("NEEDS_REVIEW", "PENDING_APPROVAL")
    with db.connect() as conn:  # one transaction: seat check + status change
        if program["max_approvals"] is not None:
            n = conn.execute("SELECT COUNT(*) FROM applications WHERE program_id=? AND status='APPROVED'", (program["id"],)).fetchone()[0]
            if n >= program["max_approvals"]:
                raise ApiError(422, "LIMIT_REACHED", f"All {program['max_approvals']} seats for this program are already approved.")
        cur = conn.execute(
            f"UPDATE applications SET status='APPROVED', decided_by=?, decision_note=?, extracted_json=?, rule_results_json=?, updated_at=? "
            f"WHERE id=? AND status IN ({','.join('?'*len(allowed))})",
            (admin["id"], note, db.dumps(fields), db.dumps(rule_eval), db.now_iso(), app_id, *allowed))
        if cur.rowcount != 1:
            raise ApiError(409, "INVALID_STATE", f"Application is {app['status']}; it cannot be approved (already decided?).")
    log_event("human_review", f"Approved by admin: {note}", "ok", app_id, admin["id"], details={"overrides": overrides or {}})
    return serialize_app(get_app(app_id))


# Plain-English meaning of each status, given to the assistant so it never answers with a raw code.
STATUS_MEANINGS = {
    "ELIGIBLE": "Eligible: both AI models agreed and every rule passed. The decision is saved.",
    "APPROVED": "Approved: an administrator gave the final approval.",
    "PENDING_APPROVAL": "Eligible and waiting for approval: all rules passed, and an administrator gives the final approval.",
    "NEEDS_CLARIFICATION": "A few details are needed: answer the questions on the application to continue.",
    "NEEDS_REVIEW": "With a human reviewer: something needs a person's check before any decision is made.",
    "NOT_ELIGIBLE": "Not eligible: one or more of the program's rules were not met.",
    "REJECTED": "Rejected: an administrator rejected this application.",
    "FAILED": "Not processed: processing stopped safely, and nothing was decided or approved.",
    "PROCESSING": "Being checked: the application is still being processed.",
}


def ask(user: dict, question: str) -> dict:
    """Answers questions ONLY from the user's own database records; unsupported answers are blocked."""
    question = preprocess.clean(question)[:500]
    if not question:
        raise ApiError(400, "EMPTY_QUESTION", "Please type a question.")
    apps = db.query("SELECT * FROM applications WHERE user_id = ? ORDER BY id DESC LIMIT 5", (user["id"],))
    records = {"applications": [
        {"id": a["id"], "program": (db.query_one("SELECT name FROM programs WHERE id=?", (a["program_id"],)) or {}).get("name"),
         "status": a["status"], "status_meaning": STATUS_MEANINGS.get(a["status"], a["status"]),
         "submitted_at": a["created_at"],
         "fields": {k: v.get("value") for k, v in db.loads(a["extracted_json"], {}).items()}}
        for a in apps
    ]}
    chain = router.cheapest_chain()
    est = router.estimate_call_cost(chain[0], preprocess.estimate_tokens(json.dumps(records) + question), 1) if chain else 0
    budget.ensure_affordable(user, est, "question")
    ctx = {"user_id": user["id"], "application_id": None, "stage": "ask"}
    try:
        res = gateway.call_with_fallback(chain, prompts.ask_messages(records, question),
                                         {"task": "ask", "records": records, "question": question}, ctx)
    except gateway.AllProvidersFailed:
        raise ApiError(503, "ALL_PROVIDERS_FAILED", "The assistant is unavailable right now.")
    obj, err = schemas.parse_json(res["text"])
    errors = [err] if err else schemas.validate(obj, schemas.ASK_SCHEMA)
    if errors:
        log_event("ask", "Answer rejected: invalid structure", "fail", None, user["id"], res["model"]["id"], prompts.ASK_VERSION, {"errors": errors})
        return {"answer": "Sorry, I could not produce a reliable answer.", "found": False, "blocked": True, "model": res["model"]["id"]}

    def resolve(path: str):
        cur = records
        for part in path.replace("]", "").replace("[", ".").split("."):
            if part == "":
                continue
            if isinstance(cur, list):
                if not part.isdigit() or int(part) >= len(cur):
                    return None
                cur = cur[int(part)]
            elif isinstance(cur, dict):
                if part not in cur:
                    return None
                cur = cur[part]
            else:
                return None
        return cur

    blocked = False
    if obj["found"]:
        support = [resolve(p) for p in obj["source_fields"]]
        if not obj["source_fields"] or any(s is None for s in support):
            blocked = True
            obj = {"answer": "This information is not available in your records.", "found": False, "source_fields": []}
    log_event("ask", f"Question answered (found={obj['found']}, blocked={blocked})", "warn" if blocked else "ok", None,
              user["id"], res["model"]["id"], prompts.ASK_VERSION, {"question": question, "answer": obj})
    return {**obj, "blocked_unsupported_answer": blocked, "model": res["model"]["id"]}
