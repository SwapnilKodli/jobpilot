# Phase 3 — Core data model, state machines, interfaces (design)

> Status: **Accepted for implementation** · 2026-10-05 · Supersedes the abridged schema in `ARCHITECTURE.md §6`
> where they differ. Scope is deliberately narrow: no HTTP connectors, no LLM calls, no web UI, no scheduler.

## 1. Phase 3 architecture

```
                 config/*.yaml  data/profile/profile.yaml   keyring (Windows Credential Manager)
                       │                 │                         │
                       ▼                 ▼                         ▼
                 jobpilot.config   jobpilot.profile         jobpilot.security.secrets
                 (AppSettings,     (CandidateProfile,       (SecretProvider, ScopedCredentials)
                  SourcesConfig,    ResumeVariants,                │
                  ScoringConfig,    completeness report)           │ only names in a source manifest
                  SearchProfiles)        │                         ▼
                       │                 │                 jobpilot.sources (JobSource protocol,
                       ▼                 ▼                  manifest, registry, SourceContext)
               ┌────────────────────────────────────┐            │ RawListing / JobDraft (no DB access)
               │ deterministic core (pure functions)│◀───────────┘
               │  pipeline.normalize  pipeline.dedupe│
               │  scoring.engine (+factors, config)  │
               └──────────────┬──────────────────────┘
                              ▼
               jobpilot.services  (the ONLY code that mutates state)
                 ApplicationService · JobService · RunRecorder
                              │  uses domain.state_machine (pure transition tables)
                              ▼
               jobpilot.storage  SQLAlchemy 2 models · SQLite · Alembic
               jobpilot.observability  structlog JSON + redaction · run_id/correlation_id · PipelineMetrics
               jobpilot.llm.port  LLMClient protocol + DisabledLLM (no SDK dependency yet)
```

Rules enforced by tests (not just convention):
- `jobpilot.sources` never imports `jobpilot.storage` or `jobpilot.services` → a source cannot touch application state.
- Only `jobpilot.services.applications` assigns `Application.status`; the ORM also rejects transitions missing from the table.
- No ORM column name may look like a credential (`password|secret|token|api_key|...`).
- `EnvSecretProvider` only reads `JOBPILOT_SECRET__*` → Claude Code's `ANTHROPIC_*` variables can never become app credentials.

## 2. Entity relationship diagram

```mermaid
erDiagram
    COMPANY ||--o{ JOB : posts
    JOB ||--o{ JOB_SCORE : "scored as"
    SEARCH_PROFILE ||--o{ JOB_SCORE : "under"
    CANDIDATE_PROFILE ||--o{ JOB_SCORE : "against"
    JOB ||--o| APPLICATION : "has at most one"
    APPLICATION ||--o{ APPLICATION_MATERIAL : "revisions"
    APPLICATION ||--o{ APPLICATION_TRANSITION : "audit log"
    APPLICATION }o--o| APPLICATION_MATERIAL : "approved revision"
    RESUME ||--o{ APPLICATION_MATERIAL : "selected in"
    CANDIDATE_PROFILE ||--o{ RESUME : "snapshot used by"
    SEARCH_PROFILE ||--o{ AGENT_RUN : "triggers"
    AGENT_RUN ||--o{ AGENT_RUN : "child runs"
    AGENT_RUN ||--o{ AGENT_EVENT : emits
    AGENT_RUN ||--o{ JOB : "discovered in"
```

Job ↔ Job duplicates are modelled by `duplicate_group_id` + `is_canonical`, not a join table.

## 3. Database schema (SQLite, managed by Alembic)

Conventions: ULID text primary keys; UTC timestamps stored as ISO-8601 text via a type that rejects naive
datetimes; enums stored as strings with CHECK constraints; JSON as SQLite JSON text.

| Table | Key columns |
|---|---|
| `companies` | `id`, `name`, `normalized_name` **UNIQUE**, `website`, `careers_url`, `tags` JSON, `quality_tier` 1–5, `notes`, `created_at`, `updated_at` |
| `jobs` | `id`, `source`, `source_job_id`, `company_id` FK, `company`, `title`, `location`, `locations` JSON, `remote_status`, `employment_type`, `experience_min_years`, `experience_max_years`, `experience_text`, `salary_min/max/currency/period`, `job_url`, `canonical_url`, `company_url`, `application_url`, `description`, `skills` JSON, `qualifications` JSON, `posted_at`, `discovered_at`, `last_seen_at`, `closed_at`, `content_hash`, `source_metadata` JSON, `first_run_id` FK, **dedupe keys** `company_key`, `title_key`, `duplicate_group_id`, `is_canonical`, `status`. **UNIQUE(source, source_job_id)**; indexes on `canonical_url`, `(company_key, title_key)`, `duplicate_group_id`, `status` |
| `job_scores` | `id`, `job_id` FK, `search_profile_id` FK?, `profile_version_id` FK?, `scoring_config_hash`, `score` 0–100, `blocked`, `reasons` JSON, `blockers` JSON, `scored_at`. UNIQUE(job, search_profile, profile_version, config_hash) |
| `candidate_profiles` | `id`, `content_hash` **UNIQUE**, `content` JSON, `source_path`, `created_at` — immutable snapshots of `profile.yaml` |
| `resumes` | `id`, `variant_key`, `label`, `file_path`, `file_sha256`, `tags` JSON, `profile_version_id` FK?, `derived_from_id` FK?, `job_id` FK? (tailored drafts only), `is_tailored_draft`, `created_at`. UNIQUE(variant_key, file_sha256) |
| `search_profiles` | `id`, `name` **UNIQUE**, `description`, `config` JSON, `config_hash`, `schedule`, `enabled`, `updated_at` |
| `applications` | `id`, `job_id` FK **UNIQUE**, `status`, `company`, `role`, `source`, `application_url`, `approved_material_id` FK?, `approved_at`, `opened_at`, `submitted_at`, `rejection_reason`, `notes`, `follow_up_date`, `created_at`, `updated_at`. **CHECK (submitted_at IS NULL OR approved_at IS NOT NULL)**; **CHECK (approved_at IS NULL) = (approved_material_id IS NULL)** |
| `application_materials` | `id`, `application_id` FK, `revision`, `created_by` (USER/SYSTEM), `generator` (`template`/`llm:<model>`/`user`), `resume_id` FK?, `resume_reason`, `match_explanation`, `concerns` JSON, `cover_letter`, `answers` JSON, `recruiter_message`, `guard_findings` JSON, `created_at`. UNIQUE(application_id, revision). Edits create a new revision; nothing is overwritten. |
| `application_transitions` | `id`, `application_id` FK, `from_status`, `to_status`, `actor`, `reason`, `material_id` FK?, `at`. **Append-only: SQLite triggers abort UPDATE/DELETE.** |
| `agent_runs` | `id`, `parent_run_id` FK?, `component` (e.g. `manager`, `source:greenhouse`), `trigger` (manual/scheduled/import), `status` (RUNNING/SUCCEEDED/PARTIAL/FAILED), `search_profile_id` FK?, `config_hash`, `metrics` JSON (`PipelineMetrics`), `error_count`, `started_at`, `finished_at` |
| `agent_events` | `id`, `run_id` FK, `seq`, `at`, `level`, `component`, `event` (stable dotted name), `correlation_id`, `job_id` FK?, `data` JSON (**redacted before insert**), `error_type`, `retryable`, `attempt`. UNIQUE(run_id, seq) |

`approval_status` from the original spec is a **derived property** of `status` (one source of truth), not a column.
No table stores credentials; `data/jobpilot.db` lives in the git-ignored `data/` directory because it holds PII.

## 4. State machines

Two machines, because a job exists long before (and usually without) an application. Read together they form the
lifecycle you sketched: `DISCOVERED → SCREENED → SHORTLISTED → MATERIALS_PENDING → READY_FOR_REVIEW → APPROVED →
APPLICATION_OPENED → SUBMITTED → …`.

### 4.1 Job

```mermaid
stateDiagram-v2
    [*] --> DISCOVERED
    DISCOVERED --> SCREENED: scored (SYSTEM)
    SCREENED --> SHORTLISTED: meets selection policy (SYSTEM) / pick (USER)
    SCREENED --> DISMISSED: blocked or below threshold (SYSTEM) / dismiss (USER)
    SHORTLISTED --> DISMISSED: dismiss (USER, SYSTEM)
    DISMISSED --> SHORTLISTED: restore (USER)
    DISCOVERED --> EXPIRED: listing gone (SYSTEM)
    SCREENED --> EXPIRED
    SHORTLISTED --> EXPIRED
    EXPIRED --> DISCOVERED: reappeared (SYSTEM)
```

### 4.2 Application

```mermaid
stateDiagram-v2
    [*] --> MATERIALS_PENDING: created for SHORTLISTED canonical job (SYSTEM)
    MATERIALS_PENDING --> READY_FOR_REVIEW: materials exist (SYSTEM, USER)
    MATERIALS_PENDING --> SKIPPED: USER
    READY_FOR_REVIEW --> APPROVED: USER only
    READY_FOR_REVIEW --> USER_REJECTED: USER
    READY_FOR_REVIEW --> SAVED_FOR_LATER: USER
    READY_FOR_REVIEW --> SKIPPED: USER
    READY_FOR_REVIEW --> MATERIALS_PENDING: regenerate (USER, SYSTEM)
    SAVED_FOR_LATER --> READY_FOR_REVIEW: USER
    SKIPPED --> READY_FOR_REVIEW: USER
    APPROVED --> READY_FOR_REVIEW: revoke approval to edit (USER)
    APPROVED --> APPLICATION_OPENED: USER
    APPROVED --> WITHDRAWN: USER
    APPLICATION_OPENED --> APPROVED: closed without submitting (USER)
    APPLICATION_OPENED --> SUBMITTED: user confirms (USER)
    APPLICATION_OPENED --> BLOCKED_NEEDS_HUMAN: CAPTCHA/MFA/login/unknown step (SYSTEM)
    APPLICATION_OPENED --> WITHDRAWN: USER
    BLOCKED_NEEDS_HUMAN --> APPLICATION_OPENED: user takes over (USER)
    BLOCKED_NEEDS_HUMAN --> SUBMITTED: USER
    BLOCKED_NEEDS_HUMAN --> WITHDRAWN: USER
    SUBMITTED --> INTERVIEWING: USER
    SUBMITTED --> EMPLOYER_REJECTED: USER
    SUBMITTED --> NO_RESPONSE: USER
    SUBMITTED --> OFFER: USER
    SUBMITTED --> WITHDRAWN: USER
    NO_RESPONSE --> INTERVIEWING: USER
    NO_RESPONSE --> EMPLOYER_REJECTED: USER
    INTERVIEWING --> OFFER: USER
    INTERVIEWING --> EMPLOYER_REJECTED: USER
    INTERVIEWING --> WITHDRAWN: USER
    OFFER --> WITHDRAWN: USER
```

Invariants (each has a test):
1. Every edge into `APPROVED` is USER-only.
2. Every path from `MATERIALS_PENDING` to `SUBMITTED` passes through `APPROVED` (graph search over the table).
3. `SUBMITTED` is USER-only (MVP: you confirm you submitted). A future HUMAN_ASSISTED helper can only reach `BLOCKED_NEEDS_HUMAN`.
4. Approval pins a specific material revision; materials can only be edited in `MATERIALS_PENDING`/`READY_FOR_REVIEW`
   (to edit after approval you must revoke, which clears `approved_at`).
5. Only canonical (non-duplicate) `SHORTLISTED` jobs get an application, and at most one per duplicate group.
6. Every transition writes an append-only `application_transitions` row.

Enforcement layers: pure transition table (`domain/state_machine.py`) → `ApplicationService` (actor + business
preconditions) → ORM `@validates` guard (rejects any status change not in the table, even by direct assignment) →
DB CHECK constraints + append-only triggers.

## 5. Package structure

```
jobpilot/
├─ pyproject.toml  uv.lock  .python-version  .gitignore  .env.example  README.md  CLAUDE.md  alembic.ini
├─ config/
│  ├─ settings.yaml               # application config (non-secret)
│  ├─ sources.yaml                # source switches + company registry/watchlists (empty for now)
│  ├─ scoring.yaml                # weights, blockers, aliases, synonyms
│  ├─ search_profiles/*.yaml
│  └─ examples/profile.example.yaml, resumes.example.yaml   # empty templates, no personal data
├─ data/  (git-ignored)  profile/profile.yaml · resumes/ · jobpilot.db · logs/
├─ src/jobpilot/
│  ├─ domain/         enums.py · ids.py · clock.py · errors.py · state_machine.py · jobs.py (JobDraft)
│  ├─ config/         settings.py · models.py (Sources/Scoring/SearchProfile) · loader.py
│  ├─ profile/        models.py (CandidateProfile, ResumeVariant) · loader.py (validate, snapshot hash, completeness)
│  ├─ security/       secrets.py (providers, ScopedCredentials) · redaction.py
│  ├─ observability/  logging.py (structlog, run/correlation ids) · metrics.py (PipelineMetrics)
│  ├─ sources/        base.py (JobSource, SourceManifest, SourceContext, RawListing, HealthStatus) · registry.py
│  ├─ pipeline/       normalize.py · dedupe.py
│  ├─ scoring/        models.py (ScoreResult, Reason) · factors.py · engine.py
│  ├─ storage/        types.py · models.py · db.py · migrations/ (Alembic)
│  ├─ services/       applications.py · jobs.py · runs.py
│  └─ llm/            port.py (LLMClient protocol, DisabledLLM)
├─ tests/  (mirrors src/, plus tests/architecture/ and tests/sources/contract.py)
└─ docs/   ARCHITECTURE.md · PHASE3_DESIGN.md
```

## 6. Interfaces

```python
# sources/base.py
class AutomationLevel(StrEnum): AUTOMATED; HUMAN_ASSISTED; MANUAL_ONLY
class AccessMethod(StrEnum): OFFICIAL_API; PUBLIC_FEED; EMAIL_ALERTS; USER_PROVIDED

class SourceManifest(BaseModel, frozen=True):
    key: str                          # "greenhouse"
    display_name: str
    access_method: AccessMethod
    discovery: AutomationLevel        # what the platform permits for finding jobs
    application: AutomationLevel      # what it permits for applying (approval is still required regardless)
    terms_url: HttpUrl | None
    terms_reviewed_on: date | None    # required whenever any level is AUTOMATED
    respects_robots_txt: bool
    max_requests_per_second: float    # 0 < x ≤ 2
    required_secrets: frozenset[str]  # the ONLY secrets the source can receive

@dataclass(frozen=True)
class SourceContext:                  # everything a source gets; deliberately no DB session
    run_id: str
    http: HttpClient                  # Protocol; polite implementation arrives in Phase 5
    credentials: ScopedCredentials
    log: structlog BoundLogger
    clock: Clock

class JobSource(Protocol):
    @property
    def manifest(self) -> SourceManifest: ...
    def discover(self, query: DiscoveryQuery, ctx: SourceContext) -> Iterator[RawListing]: ...
    def normalize(self, raw: RawListing) -> JobDraft: ...          # pure, no I/O
    def health_check(self, ctx: SourceContext) -> HealthStatus: ...

# pipeline/dedupe.py
def fingerprint(draft: JobDraft) -> JobFingerprint: ...
def decide(candidate: JobFingerprint, existing: Iterable[JobFingerprint], cfg: DedupeConfig) -> DedupeDecision
#   kind: NEW | SAME_LISTING | DUPLICATE | POSSIBLE_DUPLICATE (never merged automatically), reasons: list[str]

# scoring/engine.py
class ScoringEngine:
    def __init__(self, config: ScoringConfig) -> None: ...
    def score(self, job: ScoringJob, candidate: CandidateFacts, search: SearchCriteria, now: datetime) -> ScoreResult
# ScoreResult.model_dump() == {"score": 87, "blocked": false, "blockers": [...],
#   "reasons": [{"factor": "skill_match", "points": 25.0, "max_points": 25.0, "tag": "MATCH",
#                "explanation": "Matched 4/4 required skills: python, sql, ...", "data": {...}}], "config_hash": "..."}

# security/secrets.py
class SecretProvider(Protocol):
    def get(self, name: str) -> SecretStr | None: ...
KeyringSecretProvider(service="jobpilot") · EnvSecretProvider(prefix="JOBPILOT_SECRET__") · ChainSecretProvider
ScopedCredentials(allowed=manifest.required_secrets, provider).get(name)  # raises SecretAccessDenied otherwise

# services/applications.py
class ApplicationService:
    def create_for_job(self, job_id: str) -> Application
    def add_materials(self, app_id: str, materials: MaterialsInput, actor: Actor) -> ApplicationMaterial
    def transition(self, app_id: str, to: ApplicationStatus, actor: Actor, reason: str | None = None) -> Application

# services/runs.py
class RunRecorder:
    def start(self, component, trigger, search_profile_id=None, parent_run_id=None) -> AgentRun
    def event(self, run_id, event, level="info", **data) -> AgentEvent      # redacted, sequenced
    def finish(self, run_id, status, metrics: PipelineMetrics | None) -> AgentRun

# llm/port.py
class LLMClient(Protocol):
    def structured(self, purpose: str, system: str, user: str, schema: type[T]) -> T: ...
class DisabledLLM: raises LLMUnavailable — callers must have a deterministic fallback
```

## 7. Configuration separation

| Concern | Where | Committed? |
|---|---|---|
| Application config | `config/settings.yaml` + `JOBPILOT_*` env overrides (pydantic-settings) | yes |
| Secrets | keyring service `jobpilot` (e.g. `adzuna/app_id`), fallback env `JOBPILOT_SECRET__ADZUNA__APP_ID` | **never** |
| Candidate profile | `data/profile/profile.yaml` (template in `config/examples/`) | **never** |
| Resume files + variant index | `data/resumes/` | **never** |
| Search profiles | `config/search_profiles/*.yaml` | yes |
| Source + company registry | `config/sources.yaml` | yes |
| Scoring | `config/scoring.yaml` | yes |

Future LLM key name: `anthropic/api_key` in keyring — **not** `ANTHROPIC_API_KEY`.

## 8. Dependencies

Runtime (Phase 3 only): `sqlalchemy>=2.0`, `alembic`, `pydantic>=2.9`, `pydantic-settings`, `pyyaml`,
`structlog`, `keyring`, `rapidfuzz`, `python-ulid`.
Dev: `pytest`, `pytest-cov`, `ruff`, `mypy`, `types-PyYAML`.
Deferred until their phase: `httpx` (Phase 5), `fastapi`/`uvicorn`/`jinja2` (Phase 10), `typer` (Phase 4),
`anthropic` (LLM phase), `apscheduler` (Phase 12).

## 9. Testing strategy

- **Unit, deterministic, offline.** No network; an autouse fixture blocks sockets. Fixed clock everywhere.
- **Database models:** in-memory/tmp SQLite per test; constraint tests (unique source ids, CHECKs, FK enforcement,
  append-only triggers); Alembic `upgrade head` produces exactly the ORM metadata (no drift).
- **State machines:** exhaustive check of all (from, to, actor) triples against the table; graph invariants
  (approval reachability); service tests for preconditions and audit rows; direct ORM assignment of an illegal
  status raises.
- **Scoring:** per-factor tests incl. unknown-data neutrality; golden end-to-end example; determinism (same input →
  identical JSON); weights from config change results; blockers; reasons are JSON-serialisable.
- **Deduplication:** positive cases per rule (source id, canonical URL with tracking params, company+title+location,
  fuzzy) and negative cases that must stay separate (senior vs non-senior, intern vs full-time, different team,
  different city, different requisition id, same source with different ids → POSSIBLE only).
- **Secrets & redaction:** key-based, value-based (registered secret values), token patterns, URLs with key params,
  nested structures, structlog pipeline end-to-end; scoped credentials deny undeclared names; env provider ignores
  `ANTHROPIC_*`.
- **Source contracts:** reusable `assert_source_contract(source)` run against a fake source (Phase 5 runs it against
  real ones); manifest validation (AUTOMATED requires terms review); context has no DB handle.
- **Architecture:** import boundaries, only the service assigns `Application.status`, no credential-like columns.
- **Gates:** `uv run ruff check`, `uv run ruff format --check`, `uv run mypy`, `uv run pytest` must pass for every commit.
