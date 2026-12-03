"""HTTP API (Starlette) + static frontend.

Run:  uvicorn app.main:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import auth, budget, config, db, schemas, seed, services
from .audit import ApiError, log_event

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("eligicheck")
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


def endpoint(handler, auth_required: bool = True, admin_only: bool = False):
    """Wraps a plain function: parses JSON, checks login/role, runs it in a worker thread,
    and turns ApiError into a clean JSON error. Unexpected errors never leak details."""

    async def wrapped(request: Request):
        try:
            body = {}
            if request.method in ("POST", "PUT", "PATCH"):
                raw = await request.body()
                if raw:
                    try:
                        body = json.loads(raw)
                    except ValueError:
                        raise ApiError(400, "BAD_JSON", "Request body must be valid JSON.")
            user = None
            if auth_required:
                header = request.headers.get("authorization", "")
                token = header[7:] if header.lower().startswith("bearer ") else None
                user = await run_in_threadpool(auth.user_from_token, token)
                if admin_only:
                    auth.require_admin(user)
            result = await run_in_threadpool(handler, request, body, user)
            return JSONResponse(result)
        except ApiError as e:
            return JSONResponse({"error": {"code": e.code, "message": e.message, **e.extra}}, status_code=e.status)
        except Exception:
            log.exception("Unhandled error")
            return JSONResponse({"error": {"code": "INTERNAL_ERROR", "message": "Unexpected server error."}}, status_code=500)

    return wrapped


def _int_param(request: Request, name: str) -> int:
    try:
        return int(request.path_params[name])
    except (KeyError, ValueError):
        raise ApiError(400, "BAD_ID", f"Invalid {name}.")


# ------------------------------------------------------------------ public
def h_health(request, body, user):
    models = config.model_registry()
    return {"status": "ok", "ai_mode": config.MODE, "models": [
        {k: m[k] for k in ("id", "provider", "model", "tier", "open_weight", "price_in", "price_out")} for m in models]}


def h_login(request, body, user):
    return auth.login(str(body.get("username", "")), str(body.get("password", "")))


# ------------------------------------------------------------------ applicant + shared
def h_me(request, body, user):
    return {"user": auth.public_user(user), "budget": budget.status(user), "ai_mode": config.MODE,
            "fault_injection_enabled": config.ALLOW_FAULT_INJECTION}


def h_programs(request, body, user):
    rows = db.query("SELECT * FROM programs ORDER BY id")
    return {"programs": [{
        "id": p["id"], "name": p["name"], "description": p["description"], "fields": json.loads(p["fields_json"]),
        "rules": json.loads(p["rules_json"]), "identity_field": p["identity_field"],
        "requires_admin_approval": bool(p["requires_admin_approval"]), "max_approvals": p["max_approvals"],
        "deadline": p["deadline"], "is_open": bool(p["is_open"]), "version": p["version"]} for p in rows]}


def h_submit(request, body, user):
    try:
        program_id = int(body.get("program_id"))
    except (TypeError, ValueError):
        raise ApiError(400, "BAD_PROGRAM", "program_id is required.")
    key = body.get("idempotency_key")
    if key is not None and (not isinstance(key, str) or len(key) > 100):
        raise ApiError(400, "BAD_KEY", "idempotency_key must be a short string.")
    return services.submit(user, program_id, str(body.get("text", "")), key)


def h_clarify(request, body, user):
    return services.clarify(user, _int_param(request, "app_id"), str(body.get("text", "")))


def h_my_apps(request, body, user):
    rows = db.query("SELECT * FROM applications WHERE user_id = ? ORDER BY id DESC", (user["id"],))
    return {"applications": [services.serialize_app(r, include_input=False) for r in rows]}


def h_app_detail(request, body, user):
    app = services.get_app(_int_param(request, "app_id"))
    if user["role"] != "admin" and app["user_id"] != user["id"]:
        raise ApiError(403, "FORBIDDEN", "You can only view your own applications.")
    out = services.serialize_app(app)
    out["audit"] = db.query("SELECT ts, stage, event, status, model_id, prompt_version FROM audit_log WHERE application_id = ? ORDER BY id", (app["id"],))
    out["llm_calls"] = db.query("SELECT ts, stage, model_id, provider, attempt, status, error_type, error_message, latency_ms, "
                                "input_tokens, output_tokens, cost_usd FROM llm_calls WHERE application_id = ? ORDER BY id", (app["id"],))
    return out


def h_ask(request, body, user):
    return services.ask(user, str(body.get("question", "")))


# ------------------------------------------------------------------ admin
def h_admin_apps(request, body, user):
    status = request.query_params.get("status")
    if status:
        rows = db.query("SELECT * FROM applications WHERE status = ? ORDER BY id DESC", (status,))
    else:
        rows = db.query("SELECT * FROM applications ORDER BY id DESC LIMIT 200")
    return {"applications": [services.serialize_app(r, include_input=False) for r in rows]}


def h_decide(request, body, user):
    overrides = body.get("overrides") or {}
    if not isinstance(overrides, dict):
        raise ApiError(400, "INVALID_OVERRIDE", "overrides must be an object.")
    return services.decide(user, _int_param(request, "app_id"), str(body.get("decision", "")), str(body.get("note", ""))[:500], overrides)


def h_create_program(request, body, user):
    fields, rules = body.get("fields"), body.get("rules", [])
    schemas.validate_program_definition(fields, rules, body.get("identity_field") or None)
    name = str(body.get("name", "")).strip()
    if not name:
        raise ApiError(400, "INVALID_PROGRAM", "Program name is required.")
    if db.query_one("SELECT id FROM programs WHERE name = ?", (name,)):
        raise ApiError(409, "PROGRAM_EXISTS", "A program with this name already exists.")
    max_approvals = body.get("max_approvals")
    pid = seed.create_program({
        "name": name, "description": str(body.get("description", "")), "fields": fields, "rules": rules,
        "identity_field": body.get("identity_field") or None, "requires_admin_approval": bool(body.get("requires_admin_approval")),
        "max_approvals": int(max_approvals) if max_approvals not in (None, "") else None, "deadline": body.get("deadline") or None,
    }, user["id"])
    log_event("admin", f"Program '{name}' created", "ok", None, user["id"])
    return {"id": pid}


def h_toggle_program(request, body, user):
    pid = _int_param(request, "program_id")
    db.execute("UPDATE programs SET is_open = ? WHERE id = ?", (1 if body.get("is_open") else 0, pid))
    log_event("admin", f"Program {pid} is_open={bool(body.get('is_open'))}", "ok", None, user["id"])
    return {"ok": True}


def h_users(request, body, user):
    rows = db.query("SELECT * FROM users ORDER BY id")
    return {"users": [{**auth.public_user(u), "spent_usd": round(budget.user_spent(u["id"]), 6)} for u in rows]}


def h_create_user(request, body, user):
    uid = auth.create_user(str(body.get("username", "")).strip(), str(body.get("password", "")), str(body.get("role", "applicant")),
                           str(body.get("full_name", "")), (str(body["external_id"]) if body.get("external_id") else None),
                           body.get("budget_usd"))
    log_event("admin", f"User '{body.get('username')}' created", "ok", None, user["id"])
    return {"id": uid}


def h_set_budget(request, body, user):
    uid = _int_param(request, "user_id")
    try:
        value = float(body.get("budget_usd"))
        if value < 0:
            raise ValueError
    except (TypeError, ValueError):
        raise ApiError(400, "BAD_BUDGET", "budget_usd must be a number >= 0.")
    db.execute("UPDATE users SET budget_usd = ? WHERE id = ?", (value, uid))
    log_event("budget", f"User {uid} budget set to ${value}", "ok", None, user["id"])
    return {"ok": True}


def h_usage(request, body, user):
    return {
        "by_model": db.query("SELECT model_id, provider, COUNT(*) AS calls, SUM(status='ok') AS ok, SUM(status='error') AS errors, "
                             "SUM(status='cached') AS cached, SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens, "
                             "ROUND(SUM(cost_usd), 6) AS cost_usd, CAST(AVG(CASE WHEN status='ok' THEN latency_ms END) AS INTEGER) AS avg_latency_ms "
                             "FROM llm_calls GROUP BY model_id, provider ORDER BY calls DESC"),
        "project": {"spent_usd": round(budget.project_spent(), 6), "budget_usd": float(db.get_setting("project_budget_usd"))},
        "recent_errors": db.query("SELECT ts, model_id, error_type, error_message, application_id FROM llm_calls WHERE status='error' ORDER BY id DESC LIMIT 20"),
    }


def h_audit(request, body, user):
    return {"audit": db.query("SELECT * FROM audit_log ORDER BY id DESC LIMIT 200")}


def h_overview(request, body, user):
    """Numbers for the admin overview dashboard, all read from the database."""
    from datetime import date, timedelta
    status_counts = {r["status"]: r["n"] for r in db.query("SELECT status, COUNT(*) AS n FROM applications GROUP BY status")}
    programs = db.query("SELECT id, name FROM programs ORDER BY id")
    days = [date.today() - timedelta(days=i) for i in range(6, -1, -1)]
    rows = db.query("SELECT substr(created_at, 1, 10) AS d, program_id, COUNT(*) AS n FROM applications "
                    "WHERE substr(created_at, 1, 10) >= ? GROUP BY d, program_id", (days[0].isoformat(),))
    per_day = []
    for d in days:
        counts = {r["program_id"]: r["n"] for r in rows if r["d"] == d.isoformat()}
        per_day.append({"day": d.isoformat(), "label": d.strftime("%a"), "counts": counts, "total": sum(counts.values())})
    labels = {m["provider"]: f"{m['provider'].capitalize()}, {m['model']}" for m in config.model_registry()}
    providers = db.query("SELECT provider, COUNT(*) AS calls, SUM(status = 'error') AS errors, ROUND(SUM(cost_usd), 6) AS cost_usd "
                         "FROM llm_calls WHERE provider != 'cache' GROUP BY provider ORDER BY calls DESC")
    for p in providers:
        p["label"] = labels.get(p["provider"], p["provider"])
    recent = db.query("SELECT * FROM applications ORDER BY id DESC LIMIT 6")
    return {
        "status_counts": status_counts,
        "programs": programs,
        "per_day": per_day,
        "providers": providers,
        "provider_errors": sum(p["errors"] or 0 for p in providers),
        "recent": [services.serialize_app(r, include_input=False) for r in recent],
        "spend": {"spent_usd": round(budget.project_spent(), 6), "budget_usd": float(db.get_setting("project_budget_usd"))},
    }


SETTING_KEYS = {"project_budget_usd", "preferred_model","fault_provider_down", "fault_invalid_key", "fault_invalid_json", "fault_disagree", "fault_hallucinate"}


def h_get_settings(request, body, user):
    return {"settings": {k: db.get_setting(k) for k in sorted(SETTING_KEYS)}, "fault_injection_enabled": config.ALLOW_FAULT_INJECTION}


def h_set_settings(request, body, user):
    for k, v in body.items():
        if k not in SETTING_KEYS:
            raise ApiError(400, "BAD_SETTING", f"Unknown setting {k}.")
        if k.startswith("fault_") and not config.ALLOW_FAULT_INJECTION:
            raise ApiError(403, "FAULTS_DISABLED", "Fault injection is disabled on this server.")
        if k in ("fault_invalid_json", "fault_disagree", "fault_hallucinate"):
            if not str(v).isdigit():
                raise ApiError(400, "BAD_SETTING", f"{k} must be a whole number.")
        if k == "project_budget_usd":
            try:
                float(v)
            except ValueError:
                raise ApiError(400, "BAD_SETTING", "project_budget_usd must be a number.")
        db.set_setting(k, str(v).strip())
    log_event("admin", f"Settings changed: {body}", "warn" if any(k.startswith('fault_') for k in body) else "ok", None, user["id"])
    return h_get_settings(request, body, user)


routes = [
    Route("/api/health", endpoint(h_health, auth_required=False)),
    Route("/api/login", endpoint(h_login, auth_required=False), methods=["POST"]),
    Route("/api/me", endpoint(h_me)),
    Route("/api/programs", endpoint(h_programs)),
    Route("/api/applications", endpoint(h_submit), methods=["POST"]),
    Route("/api/applications/mine", endpoint(h_my_apps)),
    Route("/api/applications/{app_id}", endpoint(h_app_detail)),
    Route("/api/applications/{app_id}/clarify", endpoint(h_clarify), methods=["POST"]),
    Route("/api/ask", endpoint(h_ask), methods=["POST"]),
    Route("/api/admin/applications", endpoint(h_admin_apps, admin_only=True)),
    Route("/api/admin/applications/{app_id}/decision", endpoint(h_decide, admin_only=True), methods=["POST"]),
    Route("/api/admin/programs", endpoint(h_create_program, admin_only=True), methods=["POST"]),
    Route("/api/admin/programs/{program_id}/open", endpoint(h_toggle_program, admin_only=True), methods=["POST"]),
    Route("/api/admin/users", endpoint(h_users, admin_only=True)),
    Route("/api/admin/users", endpoint(h_create_user, admin_only=True), methods=["POST"]),
    Route("/api/admin/users/{user_id}/budget", endpoint(h_set_budget, admin_only=True), methods=["POST"]),
    Route("/api/admin/usage", endpoint(h_usage, admin_only=True)),
    Route("/api/admin/overview", endpoint(h_overview, admin_only=True)),
    Route("/api/admin/audit", endpoint(h_audit, admin_only=True)),
    Route("/api/admin/settings", endpoint(h_get_settings, admin_only=True)),
    Route("/api/admin/settings", endpoint(h_set_settings, admin_only=True), methods=["POST"]),
    Mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static"),
]


@contextlib.asynccontextmanager
async def lifespan(_app):
    db.init_db()
    seed.seed()
    log.info("EligiCheck started. AI mode: %s. Models: %s", config.MODE, [m["id"] for m in config.model_registry()])
    yield


app = Starlette(routes=routes, lifespan=lifespan)
