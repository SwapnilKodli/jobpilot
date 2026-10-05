# JobPilot

Personal job-search orchestration: discover openings from permitted sources, normalize and deduplicate them,
score them with transparent deterministic rules, prepare application materials, and queue everything for
**human approval**. JobPilot never submits an application on its own and never bypasses CAPTCHA, MFA, rate
limits or a platform's terms.

Status: **Phase 3** — core data model, state machines, interfaces, scoring and deduplication. No live sources,
LLM or UI yet. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) and [`docs/PHASE3_DESIGN.md`](docs/PHASE3_DESIGN.md).

## Setup

```bash
uv sync
uv run alembic upgrade head        # creates data/jobpilot.db
```

## Where things live

| What | Where | In git? |
|---|---|---|
| App settings | `config/settings.yaml` (override with `JOBPILOT_*` env vars) | yes |
| Sources & company registry | `config/sources.yaml` | yes |
| Scoring weights | `config/scoring.yaml` | yes |
| Search profiles | `config/search_profiles/*.yaml` | yes |
| Your profile (source of truth) | `data/profile/profile.yaml` — start from `config/examples/profile.example.yaml` | **no** |
| Resume files + variant index | `data/resumes/` — start from `config/examples/resumes.example.yaml` | **no** |
| Secrets | Windows Credential Manager, service `jobpilot` | **no** |

Store a secret (example, for when the Adzuna connector lands):

```bash
uv run python -c "import keyring, getpass; keyring.set_password('jobpilot', 'adzuna/app_key', getpass.getpass())"
```

## Checks

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```
