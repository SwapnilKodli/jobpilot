# JobPilot — Architecture Proposal (v0.1, DRAFT for approval)

> Status: **Proposed** · Date: 2026-10-05 · Phase 1 (inspection) + Phase 2 (architecture) deliverable.
> Nothing in this document is implemented yet. Implementation starts only after approval.

---

## 0. TL;DR

- **One deterministic orchestrator, not an LLM "manager".** The Manager is a plain Python state machine
  that schedules, delegates, retries and records. LLMs are used in exactly three narrow, sandboxed places:
  extracting structure from pasted/unstructured job text, an optional capped "fit judgement" inside scoring,
  and drafting application materials. Everything else is ordinary, testable code.
- **Connectors are plugins, not agents.** Each source is a small class implementing one interface, with a
  compliance manifest. Connectors never touch the database, never see other sources' credentials, and never
  apply to anything.
- **LinkedIn / Naukri / Indeed are not automated in the MVP.** Their terms prohibit scraping and they offer no
  candidate-side job-search API. They enter the system via *you* (paste a link/text) and, later, via parsing the
  job-alert emails they already send you (Gmail API, read-only OAuth). This is the honest, compliant route.
- **The MVP's real sources are official/public APIs:** Greenhouse, Lever and Ashby public job-board APIs (covers a
  large share of startups/product companies' career pages) + the Adzuna Jobs API (broad India coverage) + manual import.
- **Stack:** Python 3.13 + uv (already installed and used in `qrp/`), SQLite, SQLAlchemy 2 + Alembic,
  Pydantic v2, httpx, FastAPI + Jinja2 + HTMX dashboard on `127.0.0.1`, Anthropic SDK (optional), `keyring`
  (Windows Credential Manager) for secrets.
- **Human approval is enforced in code, not by convention:** an application can only reach `SUBMITTED` from
  `APPROVED`, and only `APPROVED` via a user action in the local dashboard. The "apply" step in the MVP is
  *assisted*: it opens the application page and gives you copy-ready answers; you click submit; you confirm.

---

## 1. Phase 1 — What I found in the environment

| Area | Finding | Implication |
|---|---|---|
| Existing project | `Work/jobpilot/` exists but is empty (only an empty `docs/`). Not a git repo. | Greenfield. Proposal: `git init` here; optional private GitHub repo. |
| Sibling project | `Work/qrp/` — a large, mature Python 3.13 / Rust quant-research platform (uv, ruff, mypy `--strict`, pytest, Pydantic, psycopg, OpenTelemetry, SQL migrations). Remote: `github.com/SwapnilKodli/qrp-stonks`. | **Reuse patterns, not code.** Don't depend on `qrp` (different domain, Rust build, heavy governance). Port small ideas: fail-closed log redactor (`qrp/config/secrets.py`), mandatory `run_id`/`correlation_id` on log records (`docs/logging.md`), tooling config. |
| Languages / runtimes | Python 3.13.15, uv 0.12.18, pip; Node 22 + npm; git; `gh` CLI. No Go/Java. | Python-first. Node available but not needed (HTMX avoids a JS build). |
| Containers | **Docker is not installed.** No Postgres/Redis/Mongo running locally (no listeners on 5432/6379/27017). | `qrp`'s Postgres compose stack can't run here → **SQLite** is the right default. Zero ops, single file, easy backup. |
| Secrets infra | `qrp/.env` pattern (gitignored, placeholders in `.env.example`). No vault. Windows 10 → Windows Credential Manager available via Python `keyring`. | Use `keyring` for real secrets, `.env` only for non-secret config, `.env.example` committed. |
| AI / LLM | **No `ANTHROPIC_API_KEY` / `OPENAI_API_KEY` in the environment** (the `ANTHROPIC_*` vars present belong to Claude Code itself). No LLM SDKs installed globally. | You'll need an Anthropic API key for LLM features. The system must **work without one** (deterministic scoring, template-based packages). |
| Browser automation | No Playwright/Selenium/Chromium installed. | Not needed for the MVP. Considered later only for *assisted* form-fill on permitted ATS pages, stopping before submit. |
| Reusable components | Nothing job-related exists. Globally installed: `Jinja2`, `requests`. | Start clean in an isolated uv venv. |
| Other | MongoDB Atlas MCP tools are attached to this Claude session. | That's Claude-side tooling, not app infrastructure. Not recommended — a cloud DB adds cost/credentials for no MVP benefit. |

### Constraints this creates
1. Must run on Windows 10, single machine, no Docker → everything in one Python process + one SQLite file.
2. No LLM key yet → LLM is an optional, pluggable dependency with a budget cap.
3. Your profile data must come from you (resume files / filled template). I will not invent any of it.
4. Accounts (Adzuna API key, Anthropic key, later Gmail OAuth) must be created by you; I can't create accounts.

---

## 2. Design principles applied

| Principle | Concrete decision |
|---|---|
| Deterministic > agent | Orchestrator, normalization, dedup, rule scoring, state machine, approval gate = plain code. |
| Least privilege | Connectors get an HTTP client + their *own* scoped credential only. LLM agents get text in, structured text out — no network, no DB, no credentials, no tools. Only the orchestrator writes to the DB. Only the web UI (user) can approve. |
| Compliance first | Every connector declares a manifest (access method, ToS link, robots policy, rate limit, auth, apply capability). The registry refuses to run a connector whose manifest is `access_method: scraping_prohibited`. |
| Explainability | Score = sum of named rule contributions, each with a tag and a human-readable reason. LLM contribution (if enabled) is capped, labelled separately, and never decisive alone. |
| Human control | Approval gate enforced in the state machine + DB audit log. No code path submits an application. |
| Low cost | SQLite, local process, free APIs, LLM only for shortlisted jobs, per-run and per-month token budget. |
| Easy new sources | Adding a source = one file implementing `SourceConnector` + a manifest + tests with recorded fixtures. |

---

## 3. Architecture

```
                         ┌──────────────────────────────────────────┐
  CLI / Dashboard  ───▶  │  MANAGER (deterministic orchestrator)    │ ──▶ agent_runs / run_events / agent_errors
  (manual or scheduled)  │  - loads SearchProfile                    │
                         │  - fans out to connectors (isolated)      │
                         │  - retries / per-source circuit breaker   │
                         │  - drives pipeline stages, records funnel │
                         └───────┬──────────────────────────────────┘
                                 │ SearchQuery (no DB, scoped creds)
        ┌────────────────────────┼─────────────────────────────┐
        ▼                        ▼                             ▼
  ATS Connector            Adzuna Connector             Manual Import
  (Greenhouse/Lever/Ashby  (official REST API,          (you paste URL or text;
   public board APIs,       India, API key)              LinkedIn/Naukri/Indeed jobs
   company watchlist)                                    enter here)
        └──────────────┬─────────┴───────────────┬─────────────┘
                       ▼  RawListing (stored verbatim in raw_listings)
                 NORMALIZE ─▶ VALIDATE ─▶ DEDUPLICATE      (pure functions)
                       │            [LLM Extractor only for unstructured text]
                       ▼
                 SCORE (rules from scoring.yaml) [+ optional capped LLM fit note]
                       ▼
                 RANK & SELECT (threshold, top-N, not already seen/applied)
                       ▼
                 APPLICATION PREP
                   ├─ Resume Selector (deterministic: variant tags vs job)
                   └─ Writer (LLM, profile-only inputs) ─▶ Fabrication Guard (deterministic)
                       ▼
                 PENDING_REVIEW  ──▶  Dashboard: APPROVE / REJECT / EDIT / SAVE / SKIP
                       ▼ (APPROVE, user only)
                 ASSISTED APPLY: open URL + copy-ready package; STOP at any login/CAPTCHA/MFA
                       ▼ (you click "I submitted it")
                 SUBMITTED ─▶ tracking (follow-ups, outcomes)
```

### 3.1 Which components are "agents"

| Component | Type | Why |
|---|---|---|
| Manager | Deterministic code | Scheduling/retries/state need to be predictable and testable. |
| Source connectors | Deterministic code | Parsing an API response doesn't need an LLM. |
| Job Extractor | **LLM** (small/fast model) | Only for unstructured input (pasted text, future emails) → canonical fields. Output validated by Pydantic. |
| Normalizer / Validator / Deduper | Deterministic code | Exact rules + fuzzy matching (rapidfuzz). |
| Scorer | Deterministic rules **+ optional LLM fit note** | LLM catches nuance ("FDE ≈ solutions engineering") but is capped and labelled. |
| Resume Selector | Deterministic | Tag overlap between variant and job; explainable. |
| Application Writer | **LLM** (stronger model) | Cover letter, answers, recruiter note — constrained to profile facts. |
| Fabrication Guard | Deterministic | Checks writer output against the profile (see §8). |
| Approval gate / Tracker | Deterministic + UI | Must never be delegated to a model. |

That's **2 LLM roles** (extract, write) + 1 optional (fit note). No agent-to-agent chatter.

---

## 4. Source connector strategy & compliance

> Each row's ToS position must be re-verified when the connector is built (Phase 5/11); the manifest stores the
> ToS URL and the date it was reviewed.

| Source | Access method | MVP? | Notes |
|---|---|---|---|
| **Greenhouse** job boards | Public Job Board API (`boards-api.greenhouse.io`) — intended for embedding job lists | ✅ | Per-company board token in `companies.yaml`. Read-only, no auth. |
| **Lever** postings | Public Postings API (`api.lever.co/v0/postings/<company>`) | ✅ | Same pattern. |
| **Ashby** job boards | Public Posting API (`api.ashbyhq.com/posting-api/job-board/<name>`) | ✅ | Same pattern. Popular with recent startups. |
| **Adzuna** | Official Jobs API (free key), India supported | ✅ | Broad discovery; descriptions are truncated → we keep the redirect URL and fetch nothing else from it. |
| **Manual import** | You paste a URL or job text | ✅ | ATS URLs resolved via the APIs above; other sites → you paste the text, LLM/heuristic extracts. No fetching of LinkedIn/Naukri/Indeed pages. |
| LinkedIn | ❌ No candidate job-search API; User Agreement prohibits scraping/automation | Later (email) | Parse LinkedIn **job-alert emails** in your Gmail (read-only OAuth, label filter). Apply: manual. |
| Naukri | ❌ No public API; ToS prohibits scraping | Later (email) | Same: job-alert emails. |
| Indeed | ❌ Publisher API closed to new users; ToS prohibits scraping | Later (email) | Same: job-alert emails. |
| Wellfound, Internshala, Glassdoor | No permitted API for this use | Later (email/manual) | Email alerts or manual import. |
| Google Jobs | No official API | Later, maybe | Only via a licensed provider (e.g., SerpApi, paid) — decide later. |
| Other legit feeds | HN "Who is Hiring" (Algolia API), Remotive/RemoteOK APIs (attribution required), Jooble API, SmartRecruiters/Workable public APIs | Phase 11 candidates | Add one at a time. |

### Connector rules (enforced in the shared HTTP client)
- Identifying User-Agent (`JobPilot/0.1 (+personal use; contact: <your email>)`), configurable.
- `robots.txt` checked and cached for any non-API HTML fetch; disallowed → skip + log.
- Per-host rate limit (token bucket, default ≤1 req/s, manifest can lower it) + exponential backoff on 429/5xx, honouring `Retry-After`.
- No cookie jars, no login, no header spoofing, no proxy rotation, no CAPTCHA handling — ever. A CAPTCHA/login wall
  → `HumanActionRequired` error → connector stops, run continues with other sources, item surfaces in the dashboard.

---

## 5. Authentication & secrets

```
SecretProvider (interface)
 ├─ KeyringSecretProvider   → Windows Credential Manager (default for real secrets)
 ├─ EnvSecretProvider       → environment variables (CI / fallback)
 └─ (later) OAuthTokenStore → refresh tokens stored in keyring, access tokens in memory only
```

- Secrets are referenced by name in config (`adzuna.app_key: secret://adzuna/app_key`), never inlined.
- The Manager resolves **only the secrets a connector's manifest declares**, wraps them in a `ScopedCredentials`
  object, and passes it in. A connector asking for another name gets an error.
- LLM agents never receive credentials. The LLM client holds its own key; agents call it through a port.
- Log redactor (ported idea from `qrp/config/secrets.py`): fail-closed scrubbing of keys matching
  `token|secret|key|password|authorization|cookie` before anything is written to logs or `run_events`.
- No passwords stored for job sites at all in MVP. If browser sessions are ever added, they'll use a dedicated,
  user-logged-in browser profile — JobPilot never types your password.
- `jobpilot secrets set adzuna/app_key` CLI prompts with hidden input → keyring.

---

## 6. Data model

### 6.1 Canonical enums
- `RemoteStatus`: `ONSITE | HYBRID | REMOTE | UNKNOWN`
- `EmploymentType`: `FULL_TIME | INTERNSHIP | CONTRACT | PART_TIME | NEW_GRAD | UNKNOWN`
- `JobStatus`: `NEW | SCORED | SHORTLISTED | DISMISSED | EXPIRED | APPLIED`
- `ApplicationStatus` (state machine, §9):
  `DRAFTING → PENDING_REVIEW → {APPROVED, REJECTED, SAVED_FOR_LATER, SKIPPED}`;
  `APPROVED → {APPLYING, BLOCKED_NEEDS_HUMAN}` → `SUBMITTED` → `{INTERVIEWING, OFFER, REJECTED_BY_COMPANY, NO_RESPONSE, WITHDRAWN}`
- `ApprovalStatus`: `PENDING | APPROVED | REJECTED | DEFERRED`

### 6.2 SQLite schema (abridged DDL — Alembic migrations will own the real thing)

```sql
-- IDs are ULIDs (sortable, generated in app). Timestamps are UTC ISO-8601. JSON stored as TEXT (SQLite JSON1).

CREATE TABLE companies (
  company_id      TEXT PRIMARY KEY,
  name            TEXT NOT NULL,
  normalized_name TEXT NOT NULL UNIQUE,      -- lowercase, suffixes (pvt ltd, inc) stripped
  website         TEXT,
  careers_url     TEXT,
  ats_type        TEXT,                      -- greenhouse | lever | ashby | other | NULL
  ats_token       TEXT,
  quality_tier    INTEGER,                   -- 1..5, set by you (optional)
  tags            TEXT,                      -- JSON: ["startup","product","fintech"]
  notes           TEXT,
  created_at      TEXT NOT NULL
);

CREATE TABLE agent_runs (
  run_id            TEXT PRIMARY KEY,
  parent_run_id     TEXT REFERENCES agent_runs(run_id),
  agent             TEXT NOT NULL,           -- manager | connector:greenhouse | scorer | writer ...
  search_profile_id TEXT REFERENCES search_profiles(search_profile_id),
  trigger           TEXT NOT NULL,           -- manual | scheduled | import
  status            TEXT NOT NULL,           -- RUNNING | SUCCEEDED | PARTIAL | FAILED
  metrics           TEXT,                    -- JSON funnel: found, valid, invalid, duplicates, new, scored, high_fit, drafted, queued
  started_at        TEXT NOT NULL,
  finished_at       TEXT
);

CREATE TABLE raw_listings (                  -- verbatim source payloads: re-normalize without re-fetching
  raw_id        TEXT PRIMARY KEY,
  run_id        TEXT NOT NULL REFERENCES agent_runs(run_id),
  source        TEXT NOT NULL,
  source_job_id TEXT,
  payload       TEXT NOT NULL,               -- JSON
  fetched_at    TEXT NOT NULL
);

CREATE TABLE jobs (
  job_id              TEXT PRIMARY KEY,
  source              TEXT NOT NULL,
  source_job_id       TEXT NOT NULL,
  company_id          TEXT REFERENCES companies(company_id),
  company             TEXT NOT NULL,           -- display name as listed
  title               TEXT NOT NULL,
  title_normalized    TEXT NOT NULL,
  location            TEXT,                    -- raw
  locations           TEXT,                    -- JSON normalized: [{"city":"Bengaluru","country":"IN"}]
  remote_status       TEXT NOT NULL DEFAULT 'UNKNOWN',
  employment_type     TEXT NOT NULL DEFAULT 'UNKNOWN',
  experience_min_yrs  REAL,
  experience_max_yrs  REAL,
  experience_required TEXT,                    -- raw phrase kept for explainability
  salary_min          REAL,
  salary_max          REAL,
  salary_currency     TEXT,
  salary_period       TEXT,                    -- YEAR | MONTH | HOUR
  job_url             TEXT NOT NULL,
  company_url         TEXT,
  application_url     TEXT,
  description         TEXT,                    -- plain text
  skills              TEXT,                    -- JSON, normalized via skills taxonomy
  qualifications      TEXT,                    -- JSON
  posted_at           TEXT,
  discovered_at       TEXT NOT NULL,
  last_seen_at        TEXT NOT NULL,
  closed_at           TEXT,
  content_hash        TEXT NOT NULL,           -- detects edits to a listing
  source_metadata     TEXT,                    -- JSON
  duplicate_group_id  TEXT,
  is_canonical        INTEGER NOT NULL DEFAULT 1,
  status              TEXT NOT NULL DEFAULT 'NEW',
  UNIQUE (source, source_job_id)
);
CREATE INDEX ix_jobs_dupgroup ON jobs(duplicate_group_id);
CREATE INDEX ix_jobs_company_title ON jobs(company_id, title_normalized);

CREATE TABLE profile_versions (              -- snapshot of data/profile/profile.yaml each time it changes
  profile_version_id TEXT PRIMARY KEY,
  content_hash       TEXT NOT NULL UNIQUE,
  content            TEXT NOT NULL,          -- JSON
  created_at         TEXT NOT NULL
);

CREATE TABLE resume_versions (
  resume_id            TEXT PRIMARY KEY,
  variant_key          TEXT NOT NULL,        -- swe | product_fde | data_ai | startup | general
  label                TEXT NOT NULL,
  file_path            TEXT NOT NULL,        -- under data/resumes/
  file_hash            TEXT NOT NULL,
  tags                 TEXT NOT NULL,        -- JSON: role/skill tags used by the selector
  profile_version_id   TEXT REFERENCES profile_versions(profile_version_id),
  derived_from_id      TEXT REFERENCES resume_versions(resume_id),
  job_id               TEXT REFERENCES jobs(job_id),   -- set only for tailored drafts
  is_tailored_draft    INTEGER NOT NULL DEFAULT 0,
  created_at           TEXT NOT NULL
);

CREATE TABLE search_profiles (
  search_profile_id TEXT PRIMARY KEY,
  name              TEXT NOT NULL UNIQUE,
  description       TEXT,
  config            TEXT NOT NULL,           -- JSON (mirrors config/search_profiles/*.yaml)
  config_hash       TEXT NOT NULL,
  schedule          TEXT,                    -- cron expr, NULL = manual only
  enabled           INTEGER NOT NULL DEFAULT 1,
  updated_at        TEXT NOT NULL
);

CREATE TABLE job_scores (
  score_id            TEXT PRIMARY KEY,
  job_id              TEXT NOT NULL REFERENCES jobs(job_id),
  search_profile_id   TEXT REFERENCES search_profiles(search_profile_id),
  profile_version_id  TEXT NOT NULL REFERENCES profile_versions(profile_version_id),
  scoring_config_hash TEXT NOT NULL,
  total               REAL NOT NULL,         -- 0..100
  blocked             INTEGER NOT NULL,      -- a hard BLOCKER fired
  breakdown           TEXT NOT NULL,         -- JSON [{factor,tag,points,max,reason}]
  llm_assessment      TEXT,                  -- JSON or NULL, shown separately
  scored_at           TEXT NOT NULL,
  UNIQUE (job_id, search_profile_id, profile_version_id, scoring_config_hash)
);

CREATE TABLE applications (
  application_id     TEXT PRIMARY KEY,
  job_id             TEXT NOT NULL UNIQUE REFERENCES jobs(job_id),
  score_id           TEXT REFERENCES job_scores(score_id),
  company            TEXT NOT NULL,
  role               TEXT NOT NULL,
  source             TEXT NOT NULL,
  application_url    TEXT,
  status             TEXT NOT NULL,
  approval_status    TEXT NOT NULL DEFAULT 'PENDING',
  resume_version_id  TEXT REFERENCES resume_versions(resume_id),
  resume_reason      TEXT,
  cover_letter       TEXT,
  tailored_answers   TEXT,                   -- JSON [{question, answer, fact_ids}]
  recruiter_message  TEXT,
  match_explanation  TEXT,
  concerns           TEXT,                   -- JSON list
  guard_findings     TEXT,                   -- JSON from fabrication guard
  notes              TEXT,
  revision           INTEGER NOT NULL DEFAULT 1,
  approved_at        TEXT,
  submitted_at       TEXT,
  rejection_reason   TEXT,                   -- yours (on REJECT) or company's
  follow_up_date     TEXT,
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL,
  CHECK (submitted_at IS NULL OR approved_at IS NOT NULL)   -- cannot be submitted without approval
);

CREATE TABLE application_events (            -- append-only history / audit trail
  event_id       TEXT PRIMARY KEY,
  application_id TEXT NOT NULL REFERENCES applications(application_id),
  from_status    TEXT,
  to_status      TEXT NOT NULL,
  actor          TEXT NOT NULL,               -- 'user' | 'system' | 'agent:writer' ...
  payload        TEXT,                        -- JSON (diffs on EDIT, reasons)
  at             TEXT NOT NULL
);
-- trigger: forbid UPDATE/DELETE on application_events

CREATE TABLE run_events (                     -- the trace: "LinkedIn connector → 37 found → ..."
  event_id       TEXT PRIMARY KEY,
  run_id         TEXT NOT NULL REFERENCES agent_runs(run_id),
  correlation_id TEXT,
  level          TEXT NOT NULL,
  event          TEXT NOT NULL,               -- stable name: connector.search.completed
  data           TEXT,                        -- JSON, redacted
  at             TEXT NOT NULL
);

CREATE TABLE agent_errors (
  error_id    TEXT PRIMARY KEY,
  run_id      TEXT NOT NULL REFERENCES agent_runs(run_id),
  agent       TEXT NOT NULL,
  error_type  TEXT NOT NULL,                  -- RateLimited | HumanActionRequired | ParseError | ...
  message     TEXT NOT NULL,
  retryable   INTEGER NOT NULL,
  attempt     INTEGER NOT NULL,
  context     TEXT,                           -- JSON, redacted
  at          TEXT NOT NULL
);

CREATE TABLE llm_calls (                      -- cost & audit of every model call
  call_id       TEXT PRIMARY KEY,
  run_id        TEXT REFERENCES agent_runs(run_id),
  purpose       TEXT NOT NULL,                -- extract | fit_note | write_package
  model         TEXT NOT NULL,
  input_tokens  INTEGER,
  output_tokens INTEGER,
  prompt_hash   TEXT NOT NULL,
  ok            INTEGER NOT NULL,
  at            TEXT NOT NULL
);
```

**Candidate profile is a YAML file, not DB rows.** `data/profile/profile.yaml` is the source of truth, edited by you
(or via a dashboard form that writes the YAML). On load it's validated by Pydantic and snapshotted into
`profile_versions`, so every score and package records exactly which profile it used.

### 6.3 Candidate profile shape (template — every value filled in by you)

```yaml
identity:   { name: , email: , phone: , location: , links: { linkedin: , github: , portfolio: } }
education:  [ { id: edu1, institution: , degree: , major: , start: , graduation: , gpa: , coursework: [] } ]
experience: [ { id: exp1, org: , role: , type: internship|full_time, start: , end: , location: ,
                bullets: [ { id: exp1.b1, text: , skills: [], metrics_verified: true } ] } ]
projects:   [ { id: proj1, name: , url: , bullets: [ { id: proj1.b1, text: , skills: [] } ] } ]
leadership: [ ... same shape ... ]
certifications: [ { id: , name: , issuer: , date: } ]
skills:     { languages: [], frameworks: [], tools: [], domains: [] }   # only skills you'd defend in an interview
preferences:
  roles: []              # e.g. software_engineer, product_engineer, forward_deployed_engineer
  employment_types: []   # INTERNSHIP, NEW_GRAD, FULL_TIME
  locations: []          # ordered by preference
  remote: []             # REMOTE, HYBRID, ONSITE
  salary: { currency: INR, min_annual: , min_monthly_stipend: }
  available_from:
work_authorization: { countries: [], needs_sponsorship: }
standard_answers:       # your own reusable answers; the writer may adapt tone, not facts
  notice_period:
  why_leaving:
```

Every fact has an `id`. The writer must cite fact ids; the guard checks them.

### 6.4 Search profile (YAML, version-controlled)

```yaml
name: product-fde-2027
description: Product / FDE roles suitable for a CSE student graduating in 2027
sources: [ats, adzuna]
keywords:   { any: ["forward deployed", "product engineer", "solutions engineer", "founding engineer"],
              exclude: ["senior", "staff", "principal", "10+ years"] }
locations:  [Bengaluru, Remote-India]
employment_types: [INTERNSHIP, NEW_GRAD]
max_experience_years: 1
companies: watchlist:product_startups      # named list in config/companies.yaml
schedule: "0 8 * * *"                      # used from Phase 12
selection: { min_score: 65, max_application_packages: 5 }
```

---

## 7. Scoring engine

Rule-based, configured in `config/scoring.yaml`, total normalized to 0–100.

```yaml
version: 1
blockers:                               # any hit → blocked=true, never auto-shortlisted (still visible)
  - experience_min_years_gt: 2
  - requires_sponsorship_unavailable: true
  - employment_type_not_in_preferences: true
factors:
  role_fit:           { weight: 25 }    # title/keyword match vs preferred roles (synonym table)
  required_skills:    { weight: 20 }    # coverage of job.required skills by profile.skills
  preferred_skills:   { weight: 5 }
  experience:         { weight: 10 }    # graded penalty as required years exceed yours
  education_timeline: { weight: 10 }    # graduation year / batch eligibility ("2026/2027 batch")
  location:           { weight: 10 }    # preference order
  work_mode:          { weight: 5 }
  salary:             { weight: 5 }     # neutral if unknown — never penalize missing data
  company:            { weight: 5 }     # your quality_tier + tags (startup, product)
  recency:            { weight: 5 }
llm_fit_note:         { enabled: false, max_adjustment: 10 }   # ±10 at most, labelled "LLM judgement"
```

Each factor returns `FactorResult(factor, tag, points, max, reason)`. Example rendered output:

```
78 / 100   Product Engineer (New Grad) — Acme, Bengaluru (Hybrid)
  MATCH       +18/20  required skills: Python, SQL, React (3/4; missing: Kubernetes)
  MATCH       +22/25  role: "Product Engineer" ≈ preferred role product_engineer
  PREFERENCE  +10/10  location: Bengaluru (your #1)
  BONUS        +5/5   company: tagged startup, product
  MISMATCH     +4/10  experience: asks "1–3 years"; you have internships only
  UNKNOWN      +2.5/5 salary: not listed (neutral)
  LLM NOTE     +3     "Role description emphasises customer-facing prototyping, matching proj2"
```

Skill extraction is deterministic first (curated taxonomy + aliases: `js → JavaScript`, `postgres → PostgreSQL`),
with the LLM extractor filling gaps only for unstructured imports.

---

## 8. Application preparation & anti-fabrication

1. **Resume selector** (deterministic): score each variant by tag overlap with the job's role/skills; return the
   variant + a one-line reason. Tailored resume *drafts* are post-MVP and limited to **selecting and re-ordering
   existing bullets** from the profile — never writing new facts.
2. **Writer** (LLM): input = job (title, company, description excerpt) + a *filtered* profile (only relevant facts,
   with ids) + your `standard_answers`. Output (Pydantic-validated JSON): `match_explanation`, `concerns[]`,
   `cover_letter` (optional — skipped when the job doesn't ask for one), `answers[]`, `recruiter_message`,
   and for each claim the `fact_ids` it relies on.
3. **Fabrication guard** (deterministic), findings shown in the review UI:
   - every cited `fact_id` must exist;
   - every number/percentage/date in the output must appear in a cited fact;
   - every skill/technology named must be in `profile.skills` or a cited fact;
   - employer, title, degree, dates must match the profile exactly;
   - any violation → package flagged `NEEDS_ATTENTION` (still reviewable, clearly highlighted, never silently fixed).
4. **No LLM key?** Templates fill a basic package (explanation from score breakdown, concerns from mismatches,
   your standard answers); cover letter left blank for you.

---

## 9. Human approval & application flow

```
DRAFTING ─▶ PENDING_REVIEW ─┬─ APPROVE (user) ─▶ APPROVED ─▶ APPLYING ─▶ SUBMITTED (user confirms) ─▶ outcomes…
                            ├─ EDIT (user)    ─▶ PENDING_REVIEW (revision+1, diff logged)
                            ├─ REJECT (user)  ─▶ REJECTED (reason stored; job DISMISSED, informs future scoring)
                            ├─ SAVE (user)    ─▶ SAVED_FOR_LATER (+ optional follow-up date)
                            └─ SKIP (user)    ─▶ SKIPPED
                                       APPLYING ─▶ BLOCKED_NEEDS_HUMAN (login/CAPTCHA/MFA/unknown form)
```

Enforcement, layered:
- `transition(app, to, actor)` in `domain/state_machine.py` holds the only legal-transition table; `APPROVE`
  requires `actor == "user"`; `SUBMITTED` only from `APPLYING`, which only follows `APPROVED`.
- DB `CHECK` (submitted ⇒ approved) + append-only `application_events`.
- Dashboard binds to `127.0.0.1` only, with CSRF tokens on every state-changing form.
- An architecture test asserts no module outside `web/` calls `approve()`.

**MVP "apply" = Assisted Apply.** Approve → JobPilot opens the application URL in your normal browser and shows a
side panel with the selected resume file path and copy buttons for each answer. You fill and submit. You click
"I submitted it". Later (Phase 11+), an optional Playwright helper may *pre-fill* forms on permitted ATS pages in a
visible browser — it never clicks submit, and it stops at any login, CAPTCHA, MFA, or unrecognised field.

Review card shows: job, company, score + breakdown, why it matches, concerns, guard findings, selected resume
(+ reason), cover letter, answers, recruiter message, source, application URL, and actions.

---

## 10. Observability

- Structured JSON logs (`structlog`) to `data/logs/jobpilot.jsonl`, each record carrying `run_id`, `correlation_id`
  (one per job flowing through the pipeline), `event` (stable name), redacted `data`.
- The same key events go into `run_events`, so the dashboard's **Runs** page renders the funnel:

```
run 01JA…  product-fde-2027  manual  PARTIAL  (2m14s)
  connector:greenhouse   41 found   38 valid   3 invalid
  connector:lever        12 found   12 valid
  connector:adzuna       60 found   55 valid   1 error (RateLimited, retried ×2, ok)
  dedupe                 105 → 9 duplicates, 61 already known, 35 new
  scoring                35 scored, 6 blocked, 7 ≥ 65
  prep                   5 drafted (cap 5), 1 guard warning, 2 LLM calls skipped (budget)
  queue                  5 awaiting approval
```

- Retries: `tenacity`, retry only `retryable` errors (timeouts, 429, 5xx). Per-source circuit breaker: 3 consecutive
  failed runs → source auto-paused and flagged in the UI.
- LLM spend: `llm_calls` table + per-run and per-month token caps from settings.

---

## 11. Tech stack

| Concern | Choice | Why / alternative rejected |
|---|---|---|
| Language/env | Python 3.13 + **uv** | Already installed and used in `qrp`. |
| Data models | **Pydantic v2** | Validation at every boundary (connector output, LLM output, config). |
| Database | **SQLite (WAL)** via **SQLAlchemy 2.0** + **Alembic** | No Docker, single user, tiny volume. SQLAlchemy keeps a Postgres move cheap if you ever host it. Mongo/Postgres rejected: ops/cost with no benefit now. |
| HTTP | **httpx** + shared `PoliteClient` (rate limit, robots, UA, backoff) | One place to enforce compliance. |
| Fuzzy dedup | **rapidfuzz** | Fast, MIT, no ML needed. |
| Web UI | **FastAPI + Jinja2 + HTMX** (+ Pico/Tailwind CDN css) | Single process, no JS build, real forms/state for the review queue. Streamlit rejected: awkward for stateful approve/edit workflows. React rejected: unnecessary build complexity for one user. |
| CLI | **Typer** | `jobpilot run`, `jobpilot import <url>`, `jobpilot secrets set`, `jobpilot serve`. |
| LLM | **Anthropic SDK**, behind an `LLMClient` port | Small/fast model (Haiku-class) for extraction; stronger model (Sonnet-class) for writing. Exact model IDs and budgets are config. Provider-swappable. |
| Secrets | **keyring** (Windows Credential Manager) + env fallback | No plaintext secrets on disk. |
| Scheduling | MVP: none (manual). Phase 12: **APScheduler** in the server process, or Windows Task Scheduler calling the CLI. | No Celery/Redis. |
| Logging | **structlog** + `run_events` table | |
| Quality | ruff, mypy (strict on `domain/`, `pipeline/`, `scoring/`), pytest, `respx` for HTTP fixtures | Same tooling family as `qrp`, much lighter governance. |

---

## 12. Directory structure

```
jobpilot/
├─ pyproject.toml · uv.lock · .python-version · .gitignore · .env.example · README.md · CLAUDE.md
├─ config/                         # committed, non-secret
│  ├─ settings.yaml                # paths, budgets, rate limits, model names
│  ├─ scoring.yaml
│  ├─ companies.yaml               # watchlists: name, ats_type, ats_token, tags, tier
│  ├─ skills_taxonomy.yaml
│  └─ search_profiles/*.yaml
├─ data/                           # GITIGNORED — personal data lives only here
│  ├─ profile/profile.yaml         # source of truth (you edit)
│  ├─ resumes/<variant>.pdf + resumes.yaml
│  ├─ jobpilot.db
│  └─ logs/
├─ src/jobpilot/
│  ├─ domain/          models.py · enums.py · state_machine.py · errors.py      (no I/O)
│  ├─ orchestrator/    manager.py · pipeline.py · run_context.py · retry.py
│  ├─ connectors/      base.py (interface + manifest) · registry.py · http.py
│  │                   ats/{greenhouse,lever,ashby}.py · adzuna.py · manual.py
│  ├─ pipeline/        normalize.py · validate.py · dedupe.py · skills.py         (pure)
│  ├─ scoring/         engine.py · factors.py · llm_fit.py
│  ├─ profile/         loader.py · resume_selector.py
│  ├─ prep/            builder.py · writer.py · guard.py · templates/ · prompts/
│  ├─ llm/             port.py · anthropic_client.py · budget.py
│  ├─ secrets/         provider.py · redact.py
│  ├─ storage/         db.py · tables.py · repositories.py · migrations/
│  ├─ observability/   logging.py · events.py
│  ├─ web/             app.py · routes/{queue,jobs,runs,applications,profile}.py · templates/ · static/
│  └─ cli.py
├─ tests/  (unit per module · fixtures/recorded API responses · architecture tests)
└─ docs/   ARCHITECTURE.md · adr/ · connectors/<source>.md (ToS review notes per source)
```

---

## 13. Core interfaces (sketch)

```python
# connectors/base.py
class AccessMethod(StrEnum):
    OFFICIAL_API = "official_api"; PUBLIC_FEED = "public_feed"; EMAIL = "email"; MANUAL = "manual"

class ApplyCapability(StrEnum):
    NONE = "none"; HANDOFF = "handoff"            # nothing beyond opening a URL for the user

class ConnectorManifest(BaseModel):
    name: str
    access_method: AccessMethod
    tos_url: HttpUrl
    tos_reviewed_on: date
    respects_robots: bool
    rate_limit_per_sec: float
    required_secrets: tuple[str, ...] = ()       # the ONLY secrets this connector can receive
    apply_capability: ApplyCapability = ApplyCapability.HANDOFF

class ConnectorContext(Protocol):                # what a connector is given — nothing else
    http: PoliteClient
    credentials: ScopedCredentials
    log: BoundLogger
    run_id: str

class SourceConnector(Protocol):
    manifest: ConnectorManifest
    def search(self, query: SearchQuery, ctx: ConnectorContext) -> Iterable[RawListing]: ...
    def normalize(self, raw: RawListing) -> JobDraft: ...      # pure

# pipeline (pure functions)
def validate(draft: JobDraft) -> ValidationResult: ...
def dedupe(draft: JobDraft, index: DedupeIndex) -> DedupeDecision: ...     # NEW | SAME_JOB(updated?) | DUPLICATE_OF(group)
def score(job: Job, profile: Profile, cfg: ScoringConfig, sp: SearchProfile) -> ScoreResult: ...
def select(scored: Sequence[ScoredJob], policy: SelectionPolicy) -> list[ScoredJob]: ...

# llm/port.py
class LLMClient(Protocol):
    def structured(self, purpose: str, system: str, user: str, schema: type[T]) -> T: ...   # budget-checked, logged

# prep
class ApplicationWriter(Protocol):
    def draft(self, job: Job, facts: ProfileExcerpt, answers: StandardAnswers) -> DraftPackage: ...
def guard(pkg: DraftPackage, profile: Profile) -> list[GuardFinding]: ...

# orchestrator
class Manager:
    def run(self, search_profile: str, trigger: Trigger) -> RunSummary: ...
    def import_manual(self, url_or_text: str) -> RunSummary: ...

# domain/state_machine.py
def transition(app: Application, to: ApplicationStatus, actor: Actor, **payload) -> ApplicationEvent: ...
```

**Dedup strategy:** (1) exact `(source, source_job_id)` → same job (update `last_seen_at`, re-score if
`content_hash` changed); (2) canonical URL match; (3) same normalized company + title similarity ≥ 92
(rapidfuzz token-set) + overlapping location → same `duplicate_group_id`, canonical = richest record
(ATS > Adzuna > manual). Near-misses (85–92) are kept separate but logged for tuning.

---

## 14. MVP definition

**Goal:** Manager → 3 sources → normalized DB → dedup → scoring → dashboard → tailored package → you approve.

| In MVP | Out of MVP (later phases) |
|---|---|
| ATS connector (Greenhouse + Lever + Ashby) over a company watchlist | LinkedIn/Naukri/Indeed via job-alert emails (Gmail OAuth) |
| Adzuna API connector (India) | Wellfound / Internshala / HN / Remotive / others |
| Manual import (URL for ATS, pasted text for anything else) | Playwright assisted form pre-fill |
| Normalize, validate, dedupe, rule-based scoring with explanations | LLM fit note (built but off by default) |
| Profile YAML + resume variant selection | Tailored resume drafts (bullet re-ordering) |
| Application package (LLM if key present, templates otherwise) + fabrication guard | Scheduling, analytics, follow-up reminders |
| Dashboard: Review Queue, Jobs, Runs, Applications | Multi-profile A/B on scoring weights |
| Assisted Apply + manual "submitted" confirmation + tracking | Notifications |
| Structured logs, run funnel, errors, LLM cost log | |

**MVP acceptance test:** with a 20–40 company watchlist and one search profile, `jobpilot run product-fde-2027`
completes in < 5 min, produces a correct funnel, no duplicate cards, every score has a reason list, ≤ 5 packages
land in PENDING_REVIEW, and approving one opens the real application page with copy-ready answers. Running it a
second time adds zero duplicates.

### Build order (maps to your phases)
| Step | Phase | Deliverable | Done when |
|---|---|---|---|
| 1 | 3 | Repo scaffold, Pydantic models, enums, state machine, DB + migrations | State-machine tests prove no path to SUBMITTED without user APPROVE |
| 2 | 4 | Manager + run context + events/errors + retries | Fake connector run produces funnel in `run_events` |
| 3 | 5 | Greenhouse/Lever/Ashby connector + PoliteClient | Recorded-fixture tests; live smoke run on 3 companies |
| 4 | 6 | Normalize/validate/dedupe + Adzuna + manual import | Re-run = 0 new dupes; cross-source dupes grouped |
| 5 | 7 | Scoring engine + `scoring.yaml` | Golden tests on hand-labelled jobs; every factor has a reason |
| 6 | 8 | Profile loader/snapshots + resume selector | Profile edit → new version; selection explained |
| 7 | 9 | Writer + guard + template fallback | Guard catches injected fake metric/skill in tests |
| 8 | 10 | Dashboard (queue, jobs, runs, applications) + Assisted Apply | End-to-end acceptance test above |
| — | 11 | Email-alert ingestion (LinkedIn/Naukri/Indeed), more APIs | One source at a time |
| — | 12 | Scheduler, reminders, analytics, scoring feedback from your REJECT reasons | |

---

## 15. Risks

| Risk | Impact | Mitigation |
|---|---|---|
| Platforms you care most about (LinkedIn/Naukri) can't be automated compliantly | Lower discovery coverage from those sites | Email-alert ingestion + manual import; ATS APIs cover many product companies directly. Be explicit rather than build something that gets your accounts banned. |
| ATS coverage gaps (companies on Workday, custom portals, iCIMS) | Missed jobs at large companies | Track `ats_type: other` companies as "manual check" reminders; Workday has no public API — no scraping. |
| Adzuna India data quality (truncated descriptions, stale or duplicate postings) | Noisy scores | Lower source trust weight; dedup against ATS; expiry by `last_seen_at`. |
| LLM fabrication / embellishment | Reputational harm in an application | Fact-id citations + deterministic guard + mandatory human review. |
| Experience/eligibility parsing errors ("2027 batch", "0–2 yrs") | Wrong blockers | Regex library with tests; raw phrase kept and shown; blockers never hide jobs, just demote. |
| LLM cost creep | Money | LLM only for shortlisted jobs; per-run/month caps; template fallback. |
| Profile staleness | Wrong packages | Profile versioning; dashboard banner when profile > 30 days old. |
| Local dashboard exposure | PII leak | Bind 127.0.0.1, CSRF, `data/` gitignored, logs redacted. |
| Over-engineering | Never finishing | MVP scope above; each new source must justify itself by yield. |
| ToS change over time | Compliance drift | `tos_reviewed_on` in every manifest; warn when > 6 months old. |

---

## 16. Decisions needed from you before Phase 3

1. **Location & git:** build in `Work/jobpilot/`, `git init`, optional private GitHub repo?
2. **LLM:** do you have (or want) an Anthropic API key, and a monthly spend cap? (System works without one.)
3. **Adzuna:** willing to register for a free Adzuna developer key? (You create the account; I can't.)
4. **Company watchlist:** send 20–50 target companies; I'll find which use Greenhouse/Lever/Ashby.
5. **Profile:** provide your current resume(s) (PDF/DOCX) so I can draft `profile.yaml` for *you* to verify — I won't fill gaps by guessing.
6. **UI:** OK with FastAPI + HTMX (server-rendered) rather than a React SPA?
