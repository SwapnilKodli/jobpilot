# Lever — terms review (2026-10-06)

- **API:** `GET https://api.lever.co/v0/postings/{site}?mode=json`
- **Docs:** https://github.com/lever/postings-api
- **Access:** GET is unauthenticated; the API exists so companies can build job sites from
  their published postings. Only application POSTs need a key and are rate-limited — JobPilot
  never posts.
- **robots.txt** (`api.lever.co`): `Allow: /` with `Crawl-delay: 1` — honoured by the HTTP client.
- **Rate limit:** ≤ 1 request/second.
- **Decision:** discovery AUTOMATED; application HUMAN_ASSISTED.

## Field mapping

| Lever | JobPilot |
|---|---|
| `id`, `text` | `source_job_id`, `title` |
| configured company name | `company` (Lever does not return one) |
| `hostedUrl`, `applyUrl` | `job_url`, `application_url` |
| `categories.allLocations` (fallback `categories.location`) | `location` (joined with " / ") |
| `workplaceType` (`remote`/`hybrid`/`onsite`) | `remote_status` |
| `categories.commitment` (free text) | `employment_type` — keyword rules: intern/trainee → INTERNSHIP, full time/permanent → FULL_TIME, part time, contract/temporary, graduate → NEW_GRAD; anything else UNKNOWN |
| `salaryRange` (`per-year-salary`/`per-month-salary`/`per-hour-wage`) | `salary` |
| `descriptionPlain` + `lists[]` (HTML → text) + `additionalPlain` | `description` |
| `createdAt` (epoch ms) | `posted_at` |
