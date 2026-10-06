# Job-source connectors

| Source | Access | Discovery | Applying | Terms reviewed | Rate limit |
|---|---|---|---|---|---|
| [Greenhouse](greenhouse.md) | Official public Job Board API (GET, no auth) | AUTOMATED | HUMAN_ASSISTED | 2026-10-06 | 1 req/s |
| [Lever](lever.md) | Official public Postings API (GET, no auth) | AUTOMATED | HUMAN_ASSISTED | 2026-10-06 | 1 req/s (robots `Crawl-delay: 1`) |
| [Ashby](ashby.md) | Official public posting API (GET, no auth) | AUTOMATED | HUMAN_ASSISTED | 2026-10-06 | 1 req/s |
| LinkedIn, Naukri, Indeed, Wellfound, Internshala, Glassdoor | — | not automated | MANUAL_ONLY | — | — |

LinkedIn/Naukri/Indeed and similar platforms are **not** scraped: their terms prohibit it and
they offer no candidate-side job-search API. Their jobs can enter later via manual import or
the job-alert emails they send you.

## Rules every connector follows (enforced by the shared HTTP client)

- Identifying `User-Agent` (settings.yaml `http.user_agent`), HTTPS only, no cookies, no
  header spoofing, no proxy/IP rotation.
- Per-host minimum interval: the stricter of the manifest limit, the per-source setting and
  any robots.txt `Crawl-delay`. robots.txt is honoured (a disallowed path is an error).
- Timeouts and a 25 MB response cap. HTTP 429/5xx are retried with backoff, honouring
  `Retry-After`. A login wall / CAPTCHA page stops the source as `NEEDS_HUMAN`; JobPilot
  never tries to get past it.
- Connectors only read published listings. Nothing is ever submitted: applying is always done
  by you, after you approve.

## How the ATS connectors work

These APIs return **every** open posting on a company's board. Per search, the manager keeps
only listings whose title matches the search's role keywords; the rest are counted as
**Out of Scope** and not stored. Each board is fetched separately: a removed or renamed board
(HTTP 404) is reported as a `source.board.failed` warning in `jobpilot runs <id>` while the
other boards continue; timeouts and 5xx retry the whole source.

## Adding a company

Find its board token — the last path segment of its job-board URL — and add it to
`config/sources.yaml`:

```yaml
companies:
  - { name: Example Co, tags: [startup], boards: [{ ats: greenhouse, board: exampleco }] }
```

| ATS | Board URL looks like | Token |
|---|---|---|
| Greenhouse | `boards.greenhouse.io/exampleco` or `job-boards.greenhouse.io/exampleco` | `exampleco` |
| Lever | `jobs.lever.co/exampleco` | `exampleco` |
| Ashby | `jobs.ashbyhq.com/exampleco` | `exampleco` |

## Adding a connector

One module implementing `JobSource` (`discover`, `normalize`, `health_check`, `manifest`),
one line in `src/jobpilot/sources/catalog.py`, a `sources.yaml` entry, a terms review here,
and tests: synthetic fixtures with the real field layout + `assert_source_contract`.
