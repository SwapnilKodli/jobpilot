# JobPilot

Personal job-search orchestration: discover openings from permitted sources, normalize and deduplicate them,
score them with transparent deterministic rules, prepare application materials, and queue everything for
**human approval**. JobPilot never submits an application on its own and never bypasses CAPTCHA, MFA, rate
limits or a platform's terms.

Status: **Phase 5** — live discovery from the official public job-board APIs of Greenhouse, Lever and
Ashby (29 proposed companies in `config/sources.yaml`), deterministic scoring/selection, run audit, CLI.
No LLM, no application materials, no UI yet. LinkedIn/Naukri/Indeed are not scraped.
Docs: [`docs/USAGE.md`](docs/USAGE.md) (how to run it) · [`docs/connectors/`](docs/connectors/README.md) ·
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) ·
[`docs/PHASE3_DESIGN.md`](docs/PHASE3_DESIGN.md).

## Setup

```bash
uv sync
uv run jobpilot --help             # the database is created/migrated on first run
```

## Commands

```bash
uv run jobpilot run [-p PROFILE] [--dry-run] [--json] [-v]
uv run jobpilot runs [RUN_ID]
uv run jobpilot secrets set NAME        # e.g. adzuna/app_key — hidden prompt, stored in Credential Manager
uv run jobpilot secrets check NAME
```

## Where things live

| What | Where | In git? |
|---|---|---|
| App settings (incl. retries/timeouts) | `config/settings.yaml` (override with `JOBPILOT_*` env vars) | yes |
| Sources & company registry | `config/sources.yaml` | yes |
| Scoring weights, blockers, skill vocabulary | `config/scoring.yaml` | yes |
| Search profiles | `config/search_profiles/*.yaml` | yes |
| Your profile (source of truth) | `data/profile/profile.yaml` — template `config/examples/profile.example.yaml` | **no** |
| Resume files + variant index | `data/resumes/` — template `config/examples/resumes.example.yaml` | **no** |
| Database, logs | `data/jobpilot.db`, `data/logs/` | **no** |
| Secrets | Windows Credential Manager, service `jobpilot` | **no** |

## Checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy --strict
uv run pytest
uv run alembic -x db_url=sqlite+pysqlite:///<scratch>/check.db upgrade head
uv run alembic -x db_url=sqlite+pysqlite:///<scratch>/check.db check
JOBPILOT_LIVE_TESTS=1 uv run pytest tests/live -q   # optional: real public APIs, ~5 requests
```
