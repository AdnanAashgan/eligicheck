"""Audit log + typed errors used across the backend."""
from __future__ import annotations

import logging

from . import db

log = logging.getLogger("eligicheck")


class ApiError(Exception):
    """A controlled failure that is returned to the frontend with a clear code and message."""

    def __init__(self, status: int, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}


def log_event(
    stage: str,
    event: str,
    status: str = "ok",
    application_id: int | None = None,
    user_id: int | None = None,
    model_id: str | None = None,
    prompt_version: str | None = None,
    details: dict | None = None,
) -> None:
    db.execute(
        "INSERT INTO audit_log(ts, application_id, user_id, stage, event, status, model_id, prompt_version, details_json) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            db.now_iso(),
            application_id,
            user_id,
            stage,
            event,
            status,
            model_id,
            prompt_version,
            db.dumps(details or {}),
        ),
    )
    log.info("[audit] app=%s stage=%s status=%s %s", application_id, stage, status, event)
