"""Creates the admin account and demo programs / applicants on first start."""
from __future__ import annotations

import json

from . import auth, config, db

DEMO_PROGRAMS = [
    {
        "name": "Merit Scholarship 2026",
        "description": "Scholarship for students with strong grades and family income below 5 lakh per year.",
        "identity_field": "roll_number",
        "requires_admin_approval": 0,
        "max_approvals": None,
        "fields": [
            {"name": "roll_number", "label": "roll number", "type": "string", "pattern": "^[0-9]{5,10}$",
             "aliases": ["roll number", "roll no", "registration number", "reg no"], "description": "University roll number (digits only)", "required": True},
            {"name": "cgpa", "label": "CGPA", "type": "number", "min": 0, "max": 10, "aliases": ["cgpa", "gpa"],
             "description": "Current CGPA on a 10-point scale", "required": True},
            {"name": "family_income_lakh", "label": "family income", "type": "number", "min": 0, "max": 1000,
             "aliases": ["family income", "income", "annual income"], "description": "Annual family income in lakh rupees", "required": True},
        ],
        "rules": [
            {"field": "cgpa", "op": ">=", "value": 8.0, "message": "CGPA must be at least 8.0"},
            {"field": "family_income_lakh", "op": "<", "value": 5, "message": "Family income must be below 5 lakh per year"},
        ],
    },
    {
        "name": "Summer Internship - AI Team",
        "description": "Paid summer internship. 3rd/4th year students who know Python. Only 2 seats, final approval by HR.",
        "identity_field": "roll_number",
        "requires_admin_approval": 1,
        "max_approvals": 2,
        "fields": [
            {"name": "roll_number", "label": "roll number", "type": "string", "pattern": "^[0-9]{5,10}$",
             "aliases": ["roll number", "roll no", "registration number", "reg no"], "description": "University roll number (digits only)", "required": True},
            {"name": "year_of_study", "label": "year of study", "type": "integer", "min": 1, "max": 5, "aliases": ["year"],
             "description": "Current year of study (1-5)", "required": True},
            {"name": "skills", "label": "skills", "type": "list",
             "allowed": ["python", "java", "c++", "javascript", "react", "sql", "machine learning", "deep learning"],
             "description": "Technical skills mentioned", "required": True},
            {"name": "cgpa", "label": "CGPA", "type": "number", "min": 0, "max": 10, "aliases": ["cgpa", "gpa"],
             "description": "Current CGPA on a 10-point scale", "required": True},
        ],
        "rules": [
            {"field": "year_of_study", "op": ">=", "value": 3, "message": "Must be in 3rd year or above"},
            {"field": "skills", "op": "contains", "value": "python", "message": "Must know Python"},
            {"field": "cgpa", "op": ">=", "value": 7.0, "message": "CGPA must be at least 7.0"},
        ],
    },
    {
        "name": "Hostel Room Request",
        "description": "Hostel rooms for students living far from campus.",
        "identity_field": "roll_number",
        "requires_admin_approval": 0,
        "max_approvals": None,
        "fields": [
            {"name": "roll_number", "label": "roll number", "type": "string", "pattern": "^[0-9]{5,10}$",
             "aliases": ["roll number", "roll no", "registration number", "reg no"], "description": "University roll number (digits only)", "required": True},
            {"name": "distance_km", "label": "distance from home", "type": "number", "min": 0, "max": 5000,
             "aliases": ["distance", "km away", "distance from home"], "description": "Distance from home to campus in km", "required": True},
            {"name": "room_type", "label": "room type", "type": "enum", "allowed": ["single", "double", "triple"],
             "description": "Preferred room type", "required": True},
        ],
        "rules": [
            {"field": "distance_km", "op": ">=", "value": 50, "message": "Home must be at least 50 km from campus"},
        ],
    },
]

DEMO_USERS = [
    ("riya", "riya1234", "Riya Sharma", "12204"),
    ("arjun", "arjun1234", "Arjun Mehta", "12205"),
    ("sara", "sara1234", "Sara Khan", "12206"),
]


def create_program(p: dict, created_by: int | None) -> int:
    cur = db.execute(
        "INSERT INTO programs(name, description, fields_json, rules_json, identity_field, requires_admin_approval, "
        "max_approvals, deadline, is_open, version, created_by, created_at) VALUES (?,?,?,?,?,?,?,?,1,1,?,?)",
        (p["name"], p.get("description", ""), json.dumps(p["fields"]), json.dumps(p["rules"]), p.get("identity_field"),
         int(bool(p.get("requires_admin_approval"))), p.get("max_approvals"), p.get("deadline"), created_by, db.now_iso()),
    )
    return cur.lastrowid


def seed() -> None:
    if not db.query_one("SELECT id FROM users WHERE role = 'admin'"):
        auth.create_user(config.ADMIN_USERNAME, config.ADMIN_PASSWORD, "admin", "Administrator", budget_usd=1.0)
    if not config.SEED_DEMO_DATA:
        return
    admin = db.query_one("SELECT id FROM users WHERE role = 'admin'")
    for username, password, name, ext in DEMO_USERS:
        if not db.query_one("SELECT id FROM users WHERE username = ?", (username,)):
            auth.create_user(username, password, "applicant", name, ext)
    for p in DEMO_PROGRAMS:
        if not db.query_one("SELECT id FROM programs WHERE name = ?", (p["name"],)):
            create_program(p, admin["id"])
