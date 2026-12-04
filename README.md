# JobPilot — Job search and outreach workflow engine

**Python · API integrations · workflow orchestration · human-approved actions**

A personal engineering project that turns fragmented job discovery and outreach into an auditable workflow. Discovery, scoring and drafting are separated from approval and external side effects.

Personal job-search and outreach orchestration. Two engines feed one queue:

* **Engine A — jobs:** discover openings from permitted sources → score them with transparent
  rules → decide a strategy (apply directly / tailored / human-assisted / manual / don't) →
  build a grounded application package → **you approve** → it opens as a handoff and you submit.
* **Engine B — outreach:** companies worth contacting (from your jobs and your own research) →
  one sourced decision-maker → research brief with source URLs → cold email → quality gate →
  **you approve** → outbox (or your SMTP) → follow-ups on a cadence → replies classified.

`jobpilot today` runs both and prints the few things worth your time today, ranked. Nothing is
submitted or sent without your explicit approval; nothing about you is said that is not a
verified fact in your profile; nothing about a company is said without a source. JobPilot never
bypasses CAPTCHA, MFA, rate limits or a platform's terms, never guesses email addresses, and
stops contacting anyone who opts out.

Status: **V0 vertical slice.** Live discovery from the official public job-board APIs of
Greenhouse, Lever and Ashby; deterministic scoring, strategy, packages, outreach drafting and
quality gate; CLI. No LLM yet (every writer is deterministic and gated); no UI.
Start with the [usage guide and fictional examples](docs/USAGE.md). The default sender is an outbox, not automatic email delivery.

Docs: [`docs/USAGE.md`](docs/USAGE.md) · [`docs/connectors/`](docs/connectors/README.md) ·
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) · [`docs/PHASE3_DESIGN.md`](docs/PHASE3_DESIGN.md).

## Setup

```bash
uv sync
uv run jobpilot --help             # the database is created/migrated on first run
```

## Daily use

```bash
uv run jobpilot today              # discover, prepare, research, draft -> top 5 actions
uv run jobpilot queue              # everything waiting for your decision
uv run jobpilot show E-3HD9PQ      # an email (E-), application (A-) or target (T-)
uv run jobpilot approve E-3HD9PQ   # your approval; then outbox/SMTP or application handoff
uv run jobpilot reject A-7K2QXM -r "not now"
uv run jobpilot done E-3HD9PQ      # you sent it / submitted it yourself
uv run jobpilot reply E-3HD9PQ -t "<their reply>"   # stops follow-ups; opt-outs suppressed
```

Other commands: `run [-p PROFILE] [--dry-run]` (discovery only), `runs [RUN_ID]`,
`secrets set|check NAME`.

## Where things live

| What | Where | In git? |
|---|---|---|
| App settings (incl. retries/timeouts) | `config/settings.yaml` (override with `JOBPILOT_*` env vars) | yes |
| Sources & company registry | `config/sources.yaml` | yes |
| Scoring weights, blockers, skill vocabulary | `config/scoring.yaml` | yes |
| Search profiles | `config/search_profiles/*.yaml` | yes |
| Outreach targeting, quality gate, cadence, CTAs, sender | `config/outreach.yaml` | yes |
| Your profile + proof points (source of truth) | `data/profile/profile.yaml` — template `config/examples/profile.example.yaml` | **no** |
| Resume files + variant index | `data/resumes/` — template `config/examples/resumes.example.yaml` | **no** |
| People you may contact (sourced) | `data/outreach/people.yaml` — template `config/examples/people.example.yaml` | **no** |
| Companies you researched | `data/outreach/research.yaml` — template `config/examples/research.example.yaml` | **no** |
| Prepared emails, application handoffs | `data/outbox/`, `data/handoff/` | **no** |
| Database, logs | `data/jobpilot.db`, `data/logs/` | **no** |
| Secrets (e.g. `smtp/password`) | Windows Credential Manager, service `jobpilot` | **no** |

## Release and privacy boundaries

This is an early-stage CLI, not a hosted SaaS or deployed LLM agent. The checked-in search profiles are examples for a 2027 graduate. Keep actual personal profiles, correspondence, contacts, resumes, logs and credentials local. Review every branch, tag and historical commit before changing visibility; current ignore rules do not sanitize old commits. Use fictional fixtures for public demonstrations.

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
