# EligiCheck: AI Application Eligibility Checker

**CA4 Final Project, Generative AI Foundations (CSB312)**

## What it does

EligiCheck is a general system for checking applications. The admin creates a **program**, such as a scholarship, an internship, a hostel room or a job. For each program the admin chooses:
- which details to collect, for example CGPA, income or skills
- which rules decide eligibility, for example "CGPA ≥ 8" or "must know Python"

The applicant writes their details in plain language or uploads a text document. Then:

1. **AI #1 reads the text** and fills a structured form (JSON). Each value comes with the exact quote it was taken from.
2. **The backend checks the form**: correct format, nothing invented, nothing missing, nothing contradictory. If something is missing or contradictory, it asks the applicant instead of guessing.
3. **AI #2, from a different company, reads the same text independently.** If the two AIs disagree, a human reviews the application.
4. **Fixed rules written in code make the decision**, not the AI. The backend can reject the AI's recommendation.
5. **The result is saved in the database**, every step goes into the audit log, and the applicant sees the outcome.

**Analogy:** AI #1 is a data-entry intern, AI #2 is a second intern checking the first one's work, and the backend is the strict officer who applies the rulebook and signs the decision.

The project comes with three demo programs: **Merit Scholarship**, **Summer Internship** (admin approval, 2 seats) and **Hostel Room Request**. The admin can add more without changing any code.

## Architecture

```mermaid
flowchart LR
  U[Frontend<br/>static/app.js] -->|REST + login token| API[Backend API<br/>app/main.py]
  API --> P[Orchestrator<br/>app/pipeline.py]
  P --> PRE[Preprocess<br/>clean · tokens · injection scan · chunking]
  P --> R[Model router<br/>app/llm/router.py]
  R --> G[LLM gateway<br/>app/llm/gateway.py]
  G --> M1[Groq · Llama<br/>open-weight]
  G --> M2[OpenAI]
  G --> M3[Google Gemini]
  P --> V[Schema validation<br/>app/schemas.py]
  P --> H[Hallucination guard<br/>evidence check]
  P --> VER[Verification<br/>2nd provider]
  P --> BR[Business rules<br/>app/rules.py]
  P --> B[Budget + cache<br/>app/budget.py]
  P --> DB[(SQLite<br/>applications · audit_log · llm_calls)]
```

**Workflow:** user input → preprocessing → model selection → prompt engineering → LLM processing → structured output → schema validation → multi-model verification → business rules → authorization → database → audit log → frontend confirmation

## Where each required phase is implemented

| Phase | Where |
|---|---|
| 2. Full-stack foundation | `app/main.py` (API), `app/db.py` (SQLite), `app/auth.py` (login, roles, PBKDF2 password hashing), `static/` (UI) |
| 3. LLM gateway | `app/llm/gateway.py`: 3 providers, temperature/top-p/max tokens, error classification, retries with backoff, fallback, per-call logging |
| 4. Model selection | `app/llm/router.py`: chooses by complexity, context size, quality and budget, and records the reason |
| 5. Prompt engineering | `app/prompts.py`: system/user layers, personas, few-shot example, versions, untrusted `<applicant_document>` tags |
| 6. Structured output | `app/schemas.py`: JSON Schema built from each program's fields; `pipeline.extract_validated` makes up to 2 repair retries, then fails safely |
| 7. Orchestration | `app/pipeline.py`: sequential stages, parallel chunk processing, conditional clarification, verification and human review |
| 8. Verification | `pipeline._run` step 5: a different provider runs the same extraction, and fields are compared with numeric tolerance |
| 9. Business logic | `app/rules.py` + `services.decide`: identity/authorization, eligibility, deadlines, seat limits, duplicates, idempotency, re-check on approval |
| 10. Cost and tokens | `app/budget.py`: per-user and project budgets, cost estimate before each call, cheapest-model routing when budget is low, response cache |
| 11. Security and failures | injection scan + tag isolation, keys only on the backend, timeouts / 429 / outage / 401 handling, a failure is never shown as success |
| 12. Audit and observability | `audit_log` + `llm_calls` tables, the admin "Usage & audit" tab, and the workflow timeline in the UI |
| 13. Evaluation | `evaluation/run_evaluations.py` runs all 10 tasks and writes `evaluation/results.md` |

## Run it on your computer

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env               # then put your API keys in .env
uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000 and log in as `admin / admin123` or `riya / riya1234`. All demo accounts are listed on the login page.

- With **no keys**, the app runs in **mock mode**: offline test models based on pattern matching. This lets you test the whole workflow for free.
- With **at least 2 keys**, it switches to **live mode** with real AI. Use all 3 for the final project: the brief requires 3 providers. Free keys are available from Groq (console.groq.com) and Google AI Studio.
- Prices in `app/config.py` are estimates. Check each provider's pricing page and update them.

## Run the 10 evaluation tasks

With the server running:

```bash
python evaluation/run_evaluations.py --base-url http://localhost:8000 --admin-password admin123
```

This creates fresh test users and runs every task. For each task it records the exact input, the expected behaviour, the actual result, backend evidence (application IDs, workflow stages, HTTP codes) and PASS/FAIL. Results go to `evaluation/results.md` and `results.json`, ready for the report. **Run it again on the deployed URL** so you have evidence from the deployed version, as the brief requires.

Tasks 4, 6 and 7 (and the invented value in task 3) use the admin **Failure simulator**. It safely simulates broken JSON, model disagreement, outages, wrong API keys and invented values. Everything it does is written to the audit log. Turn it off in production with `ALLOW_FAULT_INJECTION=0`.

## Deploy on ByteXL Nimbus

1. Create a Python project on Nimbus and upload or clone this folder.
2. Install the packages: `pip install -r requirements.txt`
3. Add the environment variables from `.env.example` in the platform's environment/secrets settings: the three API keys, `AI_MODE=live`, and a new `ADMIN_PASSWORD`.
4. Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT` (use the port the platform gives you; `Procfile` has the same command).
5. Open the public URL, log in, submit one application, and check that the admin "Usage & audit" tab shows real model calls. This confirms frontend → backend → database → LLM all work.
6. Run the evaluation script with `--base-url <your deployed URL>`.

The frontend is served by the same backend, so there is one URL to submit.

## Project structure

```
app/
  main.py         API routes + static frontend
  pipeline.py     the multi-stage AI workflow
  services.py     submit, clarify, admin decision, ask
  prompts.py      versioned prompts
  schemas.py      JSON schemas + validation
  rules.py        deterministic business rules
  budget.py       cost tracking, budgets, cache
  preprocess.py   cleaning, token estimate, injection scan, chunking
  auth.py, db.py, audit.py, config.py, seed.py
  llm/gateway.py  provider calls, retries, fallback, logging
  llm/router.py   model selection
  llm/mock.py     offline test models
static/           frontend (HTML, CSS, JS): dark glass theme, applicant screens + admin overview dashboard
evaluation/       evaluation runner + results
samples/          demo inputs + a long document for task 8
```

## Known limitations and future improvements
- Uploads are plain text only. PDF and image reading (OCR) could be added as another preprocessing step.
- Token counts are estimated at about 4 characters per token. A tokenizer library such as `tiktoken` would be more accurate.
- SQLite is fine for a project. A large deployment would use PostgreSQL.
- Mock models use pattern matching. They exist only for offline testing and are not real AI.
