# Using JobPilot

JobPilot finds jobs from permitted sources, scores them against your profile, and shortlists
the best few for **your** review. It never submits an application.

> Current state (Phase 5): Greenhouse, Lever and Ashby connectors are live over their
> official public APIs, for the 29 companies proposed in `config/sources.yaml` (prune or
> extend them). A full search reads ~7,000 postings and takes 1–2 minutes at 1 request/second
> per source. See [connectors/](connectors/README.md) for terms reviews and field mappings.
> The example output in §10 comes from fictional listings; a real run looks the same.

## 0. The daily loop: `jobpilot today`

```
jobpilot today
  ├─ discovery          every enabled search profile (as `jobpilot run`)
  ├─ outreach research  your notes (data/outreach/research.yaml) + companies with an unblocked
  │                     job scoring >= targeting.min_job_score -> target score with reasons
  ├─ outreach drafts    best targets first, max targeting.max_drafts_per_run:
  │                     one person (data/outreach/people.yaml, founder > CEO > CTO > ...)
  │                     -> brief (signal + source URLs + overlapping proof points)
  │                     -> email (structure A-D by signal) -> quality gate (0-100)
  │                     -> READY_FOR_REVIEW, or NEEDS_REWORK (never sendable as-is)
  ├─ follow-ups due     +3 / +7 days after the previous email, then stop
  ├─ applications       shortlisted jobs -> strategy -> grounded package -> READY_FOR_REVIEW
  └─ dashboard          counts + "the N things you should do today", ranked by value
```

Nothing is drafted for a company unless there is a legitimate reason: a sourced signal, a
proof point of yours that overlaps what they do, and a person with a **published** address.
When the person or address is missing you get a "find a sourced contact" action instead.

Then, one item at a time:

| Command | Applications (`A-…`) | Emails (`E-…`) |
|---|---|---|
| `show REF` | strategy, resume, answers, guard findings | email, quality checks, sources |
| `approve REF` | your approval → handoff opens; you submit | your approval → outbox `.eml` (or SMTP send) |
| `done REF` | you submitted it | you sent it from your mail client |
| `reject REF -r why` | declined | cancelled |
| `reply REF -t "..."` | – | classified; follow-ups stop; opt-out = permanent suppression |

`--approve-only` on `approve` records the approval without opening/sending. To send through
your own mailbox instead of the outbox, set `sender.kind: smtp` and `sender.smtp.username` in
`config/outreach.yaml` and store the app password with `jobpilot secrets set smtp/password`.

The dashboard also shows your results per email variant (structure / CTA → replied/sent), so
`config/outreach.yaml` can be revised from your own numbers rather than general advice.

## 1. Architecture flow

```
jobpilot run ──► Manager (plain Python; no LLM)
                  │
                  ├─ load search profile + your profile (data/profile/profile.yaml)
                  ├─ plan sources: listed in the profile (or all enabled) ∩ enabled ∩ implemented
                  │
                  │  for each source, one after another:
                  ├─ SourceExecutor   health check → discover (timeout, retries, result cap)
                  ├─ normalize        source → JobDraft          (bad listing → rejected)
                  ├─ scope            title matches no search keyword → out of scope (not stored)
                  ├─ enrich           skills/experience/batch year/work mode from the text
                  ├─ validate         errors reject, warnings are kept
                  ├─ deduplicate      vs. this run and every stored job
                  ├─ persist          new / updated / duplicate rows        → commit
                  │
                  ├─ score            deterministic factors + blockers (new or changed jobs only)
                  ├─ select           best eligible jobs, up to the search's pending-queue limit
                  └─ record           AgentRun (+ one child per source), AgentEvents, PipelineMetrics
```

A failing source never stops the others: its outcome is recorded (`FAILED`, `TIMED_OUT`,
`NEEDS_HUMAN`, `SKIPPED`) and the run continues. A source that hits a login wall, CAPTCHA or
MFA reports `NEEDS_HUMAN` and stops — JobPilot never tries to get past it.

## 2. Configure a search profile

One YAML file per search in `config/search_profiles/`; the file name must equal `name`.

```yaml
name: product-fde-2027
description: Product / FDE / solutions / founding roles for a 2027 graduate
sources: []                 # empty = every enabled source; or e.g. [greenhouse, lever]
roles: [product_engineer, forward_deployed_engineer, solutions_engineer, founding_engineer]
keywords:
  include: []               # sent to sources as search terms; empty = role synonyms
  exclude: [senior, staff, principal, director, head of, manager]   # title blockers
locations: [Bengaluru, India, Remote]   # ranked: a city, a country, or Remote
remote: [REMOTE, HYBRID, ONSITE]
employment_types: [INTERNSHIP, NEW_GRAD, FULL_TIME]
max_experience_years: 1     # jobs requiring more are blocked
posted_within_days: 30
selection:
  min_score: 65             # never shortlist below this
  max_application_packages: 5   # cap on this search's pending (undecided) shortlist
```

Role keys come from `role_synonyms` in `config/scoring.yaml`. Shipped profiles:
`product-fde-2027`, `swe-2027`, `ai-ml-data-2027`. Set `enabled: false` to keep a profile
but skip it in `jobpilot run`.

**Selection limit semantics.** `max_application_packages` caps how many of this search's
shortlisted jobs may be waiting for you at once. Re-running a search therefore never piles
up more; when you dismiss or act on a shortlisted job, the next run fills the free slot.

## 3. Enable or disable sources

`config/sources.yaml`:

```yaml
sources:
  greenhouse:
    enabled: true           # runs only once its connector exists (Phase 5)
    timeout_seconds: 120    # optional per-source overrides of settings.yaml `orchestrator`
    max_attempts: 3
    max_results: 300
```

A source runs only if it is **enabled here**, **implemented**, and **used by the search
profile**. Sources a profile lists explicitly but that can't run are shown as skipped with
the reason, so nothing disappears silently.

Global limits live in `config/settings.yaml`:

```yaml
orchestrator:
  source_timeout_seconds: 300
  max_results_per_source: 500
  retry: { max_attempts: 3, backoff_seconds: 2, backoff_multiplier: 2, max_backoff_seconds: 60,
           retry_on_timeout: false }
```

Only errors a source marks retryable (timeouts, HTTP 429/5xx) are retried.

## 4. Your profile

`data/profile/profile.yaml` (git-ignored) is the source of truth. It currently holds only
what you've stated: graduation year 2027, target roles, locations (Bengaluru → India →
Remote) and a preference for startups. **Skills are empty**, so skill matching scores as
"unknown" (neutral) on every job until you add them — add skills (and experience/projects)
to get sharper scores. Template: `config/examples/profile.example.yaml`.

## 5. Run a search

```bash
uv run jobpilot run                          # every enabled search profile
uv run jobpilot run -p product-fde-2027      # one profile (repeat -p for several)
uv run jobpilot run --json                   # structured result for scripts
uv run jobpilot run -v                       # also stream JSON logs to stderr
```

Logs (JSON lines with `run_id`, `source`, `event`, `status`, `duration_seconds`,
`timestamp`; secrets redacted) go to `data/logs/jobpilot.jsonl`.

## 6. Dry run

```bash
uv run jobpilot run --dry-run -p swe-2027
```

Discovers, normalizes, validates, deduplicates (against your real history), scores and
selects — then throws everything away. It works on a temporary read-only snapshot of the
database, so the real file is never written (a test checks it stays byte-identical), and
the run is not listed in `jobpilot runs`.

## 7. Inspect previous runs

```bash
uv run jobpilot runs                 # most recent first
uv run jobpilot runs 01M4677Z        # one run: any unique prefix of 6+ characters
uv run jobpilot runs 01M4677Z --json # with warning/error events
```

## 8. Secrets

```bash
uv run jobpilot secrets set adzuna/app_key     # hidden, confirmed prompt → Credential Manager
uv run jobpilot secrets check adzuna/app_key   # says where it's configured; never prints it
```

## 9. Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 1 | run failed (every source that ran failed, or the run errored) |
| 2 | usage error |
| 3 | partial success — some sources failed, the rest were kept |
| 4 | configuration error (YAML, profile, unknown search) |
| 5 | not found (run id, secret) |

## 10. Example output

Fictional listings from fake "Greenhouse/Lever/Ashby" sources, the real scoring config,
the real `product-fde-2027` profile, and your real profile file. Lever fails once with
HTTP 503 and succeeds on retry. One Northwind AI job is posted on both Greenhouse and Lever.

First run:

```
JobPilot Run
──────────────────────────────────────────────
Search profile: product-fde-2027
Run ID:         01M4677ZWQZJ02463R1CQF2RGV

Sources:
  Ashby            3 discovered
  Greenhouse       6 discovered
  Lever            4 discovered (1 retry)

Pipeline:
  Discovered         13
  Valid              13
  Rejected            0
  Duplicates          1
  Previously Seen     0
  New                12
  Updated             0
  Scored             12
  High Fit            3
  Blocked             3
  Selected            5

Selected for review:
  1. [ 75] Forward Deployed Engineer — Northwind AI (greenhouse)
  2. [ 75] Product Engineer Intern — Northwind AI (greenhouse)
  3. [ 74] Solutions Engineer - Graduate — Meridian (ashby)
  4. [ 66] Solutions Engineer — Quanta Cloud (greenhouse)
  5. [ 65] Product Engineer — Lumen Labs (greenhouse)

Run status: SUCCESS
Duration:   0.2s
```

The three blocked jobs were "Senior Product Engineer" (seniority, 5+ years), "Staff
Solutions Engineer" (seniority, 8+ years) and a founding role requiring 3+ years. A London
role scored 0 on location and was not selected.

Same search again, same listings (idempotent: nothing new, nothing re-scored, queue full):

```
Pipeline:
  Discovered         13
  Valid              13
  Rejected            0
  Duplicates          0
  Previously Seen    13
  New                 0
  Updated             0
  Scored              0
  High Fit            3
  Blocked             3
  Selected            0
```

`jobpilot runs`:

```
RUN ID                      STARTED (UTC)     PROFILE             STATUS     DURATION  FOUND   NEW  SEL
01M467806SZVF572JN65SNT066  2026-10-05 14:24  product-fde-2027    SUCCEEDED      0.2s     13     0    0
01M4677ZWQZJ02463R1CQF2RGV  2026-10-05 14:24  product-fde-2027    SUCCEEDED      0.2s     13    12    5
```
