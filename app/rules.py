"""Deterministic business rules. No AI here: plain code that can say NO to any AI recommendation."""
from __future__ import annotations

from datetime import date

_OPS = {
    ">=": lambda a, b: a >= b,
    "<=": lambda a, b: a <= b,
    ">": lambda a, b: a > b,
    "<": lambda a, b: a < b,
    "==": lambda a, b: a == b,
    "!=": lambda a, b: a != b,
    "in": lambda a, b: a in b,
    "not_in": lambda a, b: a not in b,
    "contains": lambda a, b: b in (a or []),
    "contains_all": lambda a, b: all(x in (a or []) for x in b),
    "contains_any": lambda a, b: any(x in (a or []) for x in b),
}


def _norm(v):
    return v.strip().lower() if isinstance(v, str) else v


def program_is_open(program: dict) -> tuple[bool, str]:
    if not program["is_open"]:
        return False, "This program is closed."
    if program.get("deadline"):
        try:
            if date.today() > date.fromisoformat(program["deadline"]):
                return False, f"The deadline ({program['deadline']}) has passed."
        except ValueError:
            pass
    return True, "Program is open."


def evaluate(program: dict, rules: list, values: dict, user: dict) -> dict:
    results = []

    # 1. Authorization: an applicant may only apply for themselves.
    identity_field = program.get("identity_field")
    if identity_field and user.get("external_id"):
        given = values.get(identity_field)
        ok = given is not None and _norm(str(given)) == _norm(str(user["external_id"]))
        results.append({
            "kind": "authorization",
            "rule": f"{identity_field} must match your account ({user['external_id']})",
            "passed": ok,
            "message": "Identity matches the logged-in account." if ok
            else f"Applicants can only apply for themselves: {identity_field} '{given}' does not match the account.",
        })

    # 2. Program availability.
    ok, msg = program_is_open(program)
    results.append({"kind": "program", "rule": "Program must be open", "passed": ok, "message": msg})

    # 3. Eligibility rules defined by the admin.
    for r in rules:
        value = values.get(r["field"])
        label = r.get("message") or f"{r['field']} {r['op']} {r['value']}"
        if value is None:
            results.append({"kind": "eligibility", "rule": label, "passed": False,
                            "message": f"'{r['field']}' is missing, so the rule cannot pass."})
            continue
        a, b = value, r["value"]
        if isinstance(a, str) or isinstance(b, str):
            a = _norm(a)
            b = [_norm(x) for x in b] if isinstance(b, list) else _norm(b)
        if isinstance(a, list):
            a = [_norm(x) for x in a]
        try:
            passed = bool(_OPS[r["op"]](a, b))
        except TypeError:
            passed = False
        results.append({"kind": "eligibility", "rule": label, "passed": passed,
                        "message": f"{r['field']} = {value!r} -> {'passes' if passed else 'fails'}"})

    return {"passed": all(x["passed"] for x in results), "results": results}
