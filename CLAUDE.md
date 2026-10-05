# CLAUDE.md — JobPilot working agreement

Personal job-search orchestrator. Read `docs/ARCHITECTURE.md` and `docs/PHASE3_DESIGN.md` before changing structure.

## Non-negotiables
- **Human approval:** nothing reaches `SUBMITTED` without a USER `APPROVED` transition. Never add a code path that submits an application.
- **Platform compliance:** no scraping where terms prohibit it, no CAPTCHA/MFA/anti-bot bypass, no detection evasion, no automatic account actions. If a platform doesn't permit automation, the source stops at a human-assisted step.
- **No fabrication:** never invent or infer candidate facts. `data/profile/profile.yaml` is the source of truth; resume files are source documents.
- **Secrets:** keyring (service `jobpilot`) or `JOBPILOT_SECRET__*` env vars only. Never read Claude Code's `ANTHROPIC_*` vars as app credentials. Never put credentials in the DB, logs or source objects.
- **Deterministic first:** plain functions/services over agents. LLMs only behind `jobpilot.llm.port.LLMClient`, always with a deterministic fallback.
- Personal data lives only in git-ignored `data/`.

## Layering
- `sources/` must not import `storage/` or `services/`.
- Only `services/applications.py` changes `Application.status`; only `services/jobs.py` changes `Job.status`.
- Pure modules (`domain/`, `pipeline/`, `scoring/`) do no I/O and take time from a `Clock`/`now` argument.

## Commands
```bash
uv sync
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
uv run alembic revision --autogenerate -m "..."   # then hand-review; SQLite triggers live in storage/ddl.py
```
