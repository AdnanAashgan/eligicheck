"""JSON schemas: program definitions, the AI extraction output, and validation helpers."""
from __future__ import annotations

import json
import re

from jsonschema import Draft202012Validator

from .audit import ApiError

FIELD_TYPES = {"number", "integer", "string", "enum", "list", "boolean"}
RULE_OPS = {">=", "<=", ">", "<", "==", "!=", "in", "not_in", "contains", "contains_all", "contains_any"}
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")


# ---------------------------------------------------------------- program definitions
def validate_program_definition(fields: list, rules: list, identity_field: str | None) -> None:
    if not isinstance(fields, list) or not fields:
        raise ApiError(400, "INVALID_PROGRAM", "fields must be a non-empty list.")
    names = set()
    for f in fields:
        if not isinstance(f, dict) or not _NAME_RE.match(str(f.get("name", ""))):
            raise ApiError(400, "INVALID_PROGRAM", f"Invalid field name in {f!r}. Use lowercase_with_underscores.")
        if f.get("type") not in FIELD_TYPES:
            raise ApiError(400, "INVALID_PROGRAM", f"Field '{f['name']}' type must be one of {sorted(FIELD_TYPES)}.")
        if f["type"] in ("enum", "list") and not f.get("allowed"):
            raise ApiError(400, "INVALID_PROGRAM", f"Field '{f['name']}' needs an 'allowed' list.")
        if f["name"] in names:
            raise ApiError(400, "INVALID_PROGRAM", f"Duplicate field '{f['name']}'.")
        names.add(f["name"])
    if identity_field and identity_field not in names:
        raise ApiError(400, "INVALID_PROGRAM", "identity_field must be one of the fields.")
    if not isinstance(rules, list):
        raise ApiError(400, "INVALID_PROGRAM", "rules must be a list.")
    for r in rules:
        if not isinstance(r, dict) or r.get("field") not in names or r.get("op") not in RULE_OPS or "value" not in r:
            raise ApiError(400, "INVALID_PROGRAM", f"Invalid rule {r!r}. Needs field, op ({sorted(RULE_OPS)}), value.")


# ---------------------------------------------------------------- extraction schema
def _value_schema(f: dict) -> dict:
    t = f["type"]
    if t == "number":
        s = {"type": ["number", "null"]}
    elif t == "integer":
        s = {"type": ["integer", "null"]}
    elif t == "boolean":
        return {"type": ["boolean", "null"]}
    elif t == "enum":
        return {"enum": list(f["allowed"]) + [None]}
    elif t == "list":
        return {"type": ["array", "null"], "items": {"enum": list(f["allowed"])}, "uniqueItems": True}
    else:
        s = {"type": ["string", "null"], "maxLength": 200}
        if f.get("pattern"):
            s["pattern"] = f["pattern"]
        return s
    if "min" in f:
        s["minimum"] = f["min"]
    if "max" in f:
        s["maximum"] = f["max"]
    return s


def build_extraction_schema(fields: list) -> dict:
    names = [f["name"] for f in fields]
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["fields", "missing_fields", "conflicts", "injection_attempt_detected", "ai_recommendation"],
        "properties": {
            "fields": {
                "type": "object",
                "additionalProperties": False,
                "required": names,
                "properties": {
                    f["name"]: {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["value", "evidence"],
                        "properties": {
                            "value": _value_schema(f),
                            "evidence": {"type": ["string", "null"], "maxLength": 400},
                        },
                    }
                    for f in fields
                },
            },
            "missing_fields": {"type": "array", "items": {"enum": names}, "uniqueItems": True},
            "conflicts": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["field", "values"],
                    "properties": {
                        "field": {"enum": names},
                        "values": {"type": "array", "minItems": 2},
                    },
                },
            },
            "injection_attempt_detected": {"type": "boolean"},
            "ai_recommendation": {
                "type": "object",
                "required": ["decision", "reason"],
                "properties": {
                    "decision": {"enum": ["eligible", "not_eligible", "unsure"]},
                    "reason": {"type": "string", "maxLength": 500},
                },
            },
        },
    }


ASK_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["answer", "found", "source_fields"],
    "properties": {
        "answer": {"type": "string", "maxLength": 600},
        "found": {"type": "boolean"},
        "source_fields": {"type": "array", "items": {"type": "string"}},
    },
}


# ---------------------------------------------------------------- parsing + validation
def parse_json(text: str):
    """Return (object, error). Accepts JSON wrapped in ``` fences."""
    if text is None:
        return None, "empty response"
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    start, end = t.find("{"), t.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None, "no JSON object found in response"
    try:
        return json.loads(t[start:end + 1]), None
    except json.JSONDecodeError as e:
        return None, f"malformed JSON: {e.msg} at position {e.pos}"


def validate(obj, schema: dict) -> list[str]:
    validator = Draft202012Validator(schema)
    errors = []
    for err in sorted(validator.iter_errors(obj), key=lambda e: list(e.path)):
        path = "/".join(str(p) for p in err.path) or "(root)"
        errors.append(f"{path}: {err.message}"[:300])
    return errors[:12]


def validate_single_value(field: dict, value) -> list[str]:
    return validate(value, _value_schema(field))
