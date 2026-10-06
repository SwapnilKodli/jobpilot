# Greenhouse — terms review (2026-10-06)

- **API:** `GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs?content=true`
- **Docs:** https://docs.greenhouse.io/job-board.html (moved from developers.greenhouse.io)
- **Access:** the documentation states Job Board data is publicly available and that GET
  endpoints need no authentication. Intended for building careers pages and other consumers
  of published job listings. Only the application-submission POST requires the employer's
  API key — JobPilot never calls it.
- **robots.txt** (`boards-api.greenhouse.io`): disallows only `/embed/`; `/v1/boards/` is allowed.
- **Rate limits:** none documented; JobPilot uses ≤ 1 request/second.
- **Decision:** discovery AUTOMATED; application HUMAN_ASSISTED (you apply on the company page).

## Field mapping

| Greenhouse | JobPilot |
|---|---|
| `id` | `source_job_id` |
| `title` · configured company name (`company_name` is the board's display name, e.g. "Rubrik Job Board", kept in metadata) | `title`, `company` |
| `absolute_url` | `job_url`, `application_url` |
| `location.name` | `location` |
| `content` (entity-escaped HTML) | `description` (unescaped, converted to text) |
| `first_published` (fallback `updated_at`) | `posted_at` |
| `requisition_id` | `requisition_id` — only if it looks like an id ("See Opening ID" is dropped) |
| `departments[].name`, `offices[].name`, `internal_job_id` | `source_metadata` |

No employment type or remote flag is provided; enrichment infers them only from explicit
words in the title/location (e.g. "Intern", "Remote").
