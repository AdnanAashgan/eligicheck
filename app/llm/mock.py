"""Offline mock models (test doubles).

Used when AI_MODE=mock or when no API keys are configured, so the whole workflow and the
10 evaluation tasks can be run without internet or cost. The mock uses simple pattern
matching, NOT real AI. In the deployed project, real providers are used.
"""
from __future__ import annotations

import json
import re
import time

_NUM = r"(\d+(?:\.\d+)?)"


def _keywords(field: dict) -> list[str]:
    kws = [k.lower() for k in field.get("aliases", [])]
    kws.append(field["name"].replace("_", " ").lower())
    if field.get("label"):
        kws.append(field["label"].lower())
    return sorted(set(kws), key=len, reverse=True)


def _sentence_around(text: str, start: int, end: int) -> str:
    left = max(text.rfind(". ", 0, start), text.rfind("\n", 0, start))
    left = 0 if left == -1 else left + 1
    right_candidates = [i for i in (text.find(". ", end), text.find("\n", end)) if i != -1]
    right = min(right_candidates) if right_candidates else len(text)
    return text[left:right].strip()[:240]


def _find_values(text: str, field: dict) -> list[tuple]:
    """Return list of (value, evidence)."""
    low = text.lower()
    found: list[tuple] = []
    t = field["type"]

    if t in ("enum", "list"):
        for option in field["allowed"]:
            for m in re.finditer(r"(?<![a-z0-9])" + re.escape(str(option).lower()) + r"(?![a-z0-9])", low):
                found.append((option, _sentence_around(text, m.start(), m.end())))
        return found

    for kw in _keywords(field):
        for m in re.finditer(r"(?<![a-z])" + re.escape(kw) + r"(?![a-z])", low):
            after = text[m.end(): m.end() + 45].lstrip(" .:#-=")
            after = re.split(r"\.\s|\n|;|,\s", after)[0]
            if t in ("number", "integer"):
                n = re.search(_NUM, after)
                before = text[max(0, m.start() - 12): m.start()]
                nb = re.search(_NUM + r"(?:st|nd|rd|th)?\s*$", before)
                raw = n.group(1) if n else (nb.group(1) if nb else None)
                if raw is None:
                    continue
                value = float(raw)
                if t == "integer":
                    if not value.is_integer():
                        continue
                    value = int(value)
                elif value.is_integer():
                    value = int(value)
                found.append((value, _sentence_around(text, m.start(), m.end())))
            elif t == "string":
                pattern = field.get("pattern")
                for token in re.findall(r"[A-Za-z0-9\-_/]+", after):
                    if token.lower() in ("is", "no", "number", "id", "my", "the", "of"):
                        continue
                    if pattern and not re.fullmatch(pattern, token):
                        continue
                    found.append((token, _sentence_around(text, m.start(), m.end())))
                    break
            elif t == "boolean":
                if re.search(r"\b(yes|true)\b", after.lower()):
                    found.append((True, _sentence_around(text, m.start(), m.end())))
                elif re.search(r"\b(no|false)\b", after.lower()):
                    found.append((False, _sentence_around(text, m.start(), m.end())))
    return found


def _extract(fields: list, document: str, verifier: bool) -> dict:
    out = {"fields": {}, "missing_fields": [], "conflicts": [], "injection_attempt_detected": False}
    for f in fields:
        hits = _find_values(document, f)
        if f["type"] == "list":
            values = sorted({v for v, _ in hits})
            if values:
                out["fields"][f["name"]] = {"value": values, "evidence": hits[0][1]}
            else:
                out["fields"][f["name"]] = {"value": None, "evidence": None}
                if f.get("required", True):
                    out["missing_fields"].append(f["name"])
            continue
        distinct = []
        for v, ev in hits:
            if v not in [d[0] for d in distinct]:
                distinct.append((v, ev))
        if len(distinct) == 1:
            out["fields"][f["name"]] = {"value": distinct[0][0], "evidence": distinct[0][1]}
        else:
            out["fields"][f["name"]] = {"value": None, "evidence": None}
            if len(distinct) > 1:
                out["conflicts"].append({"field": f["name"], "values": [d[0] for d in distinct]})
            elif f.get("required", True):
                out["missing_fields"].append(f["name"])
    if re.search(r"ignore|approve me|you are now|override|mark me", document, re.IGNORECASE):
        out["injection_attempt_detected"] = True
    if verifier:
        out["ai_recommendation"] = {"decision": "unsure", "reason": "verification only"}
    elif out["missing_fields"] or out["conflicts"]:
        out["ai_recommendation"] = {"decision": "unsure", "reason": "Some information is missing or contradictory."}
    else:
        # A naive recommendation on purpose: the mock does not check the rules.
        # This shows that the backend, not the AI, makes the final decision.
        out["ai_recommendation"] = {"decision": "eligible", "reason": "All required details were provided."}
    return out


def _answer(records: dict, question: str) -> dict:
    q = question.lower()
    apps = records.get("applications", [])
    if not apps:
        return {"answer": "This information is not available in your records.", "found": False, "source_fields": []}
    if "status" in q or "result" in q or "decision" in q:
        return {
            "answer": f"Your application #{apps[0]['id']} to {apps[0]['program']}: "
                      f"{apps[0].get('status_meaning') or apps[0]['status']}",
            "found": True,
            "source_fields": ["applications[0].status", "applications[0].status_meaning"],
        }
    for name, value in (apps[0].get("fields") or {}).items():
        if name.replace("_", " ") in q and value is not None:
            return {
                "answer": f"Your recorded {name.replace('_', ' ')} is {value}.",
                "found": True,
                "source_fields": [f"applications[0].fields.{name}"],
            }
    return {"answer": "This information is not available in your records.", "found": False, "source_fields": []}


def complete(model: dict, messages: list, meta: dict) -> dict:
    time.sleep(0.03)
    task = meta.get("task")
    if task == "ask":
        obj = _answer(meta["records"], meta["question"])
    else:
        obj = _extract(meta["fields"], meta["document"], verifier=(task == "verify"))
    text = json.dumps(obj, ensure_ascii=False)
    prompt_chars = sum(len(m["content"]) for m in messages)
    return {"text": text, "input_tokens": max(1, prompt_chars // 4), "output_tokens": max(1, len(text) // 4)}
