# Ashby — terms review (2026-10-06)

- **API:** `GET https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true`
- **Docs:** https://developers.ashbyhq.com/docs/public-job-posting-api
- **Access:** unauthenticated and public; designed for organisations to populate their
  careers pages. Postings with `isListed: false` are meant to be reachable only via a direct
  link — **JobPilot skips them**.
- **robots.txt** (`api.ashbyhq.com`): returns 401 (no rules published); treated as "no rules".
- **Rate limits:** none documented; JobPilot uses ≤ 1 request/second.
- **Decision:** discovery AUTOMATED; application HUMAN_ASSISTED.

## Field mapping

| Ashby | JobPilot |
|---|---|
| `id`, `title` | `source_job_id`, `title` |
| configured company name | `company` |
| `jobUrl`, `applyUrl` | `job_url`, `application_url` |
| `location` + `secondaryLocations[].location` | `location` (joined with " / ") |
| `workplaceType` (`OnSite`/`Remote`/`Hybrid`), else `isRemote` | `remote_status` |
| `employmentType` (`FullTime`/`PartTime`/`Intern`/`Contract`/`Temporary`) | `employment_type` |
| `compensation.summaryComponents[]` where `compensationType == "Salary"` | `salary` |
| `descriptionPlain` (fallback `descriptionHtml` → text) | `description` |
| `publishedAt` | `posted_at` |
