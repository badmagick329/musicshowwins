# KpopWins

[![CI](https://github.com/badmagick329/musicshowwins/actions/workflows/ci.yaml/badge.svg?branch=main)](https://github.com/badmagick329/musicshowwins/actions/workflows/ci.yaml)

A searchable archive of every K-pop music show win since 2014, with win counts,
rankings and histories by artist, song, show and year.

**Live:** [kpopwins.info](https://kpopwins.info)

[![KpopWins home page](.github/readme/home.png)](https://kpopwins.info)

- **Seven music shows.** The original six charts are joined by Arirang's
  SHOW K-POP from October 19, 2026. Korean dates identify the awards.
- **Verified results.** One explicit official result, one Soompi report or
  two independent reports can establish a winner. Unmatched credits,
  contradictions and overdue results enter Django admin review. Wikipedia
  reconciles reviewed history daily. Win videos still require reviewed
  manifests.
- **API and frontend.** A private Django REST API with OpenAPI docs feeds a
  Next.js App Router frontend with tag-based caching and warming.

```mermaid
flowchart LR
    W[Reviewed Wikipedia history] --> S[Reconcile by show and date]
    C[Official charts and reporting] --> S
    S --> P[(PostgreSQL)]
    S -- conflicts and gaps --> R[Review queue]
    R --> P
    V[YouTube / Reddit] --> O[Operator tools] --> R
    P --> A[Django REST API] --> N[Next.js frontend]
```

**Stack:** Python 3.13, Django, Django REST Framework, PostgreSQL, Next.js 16,
TypeScript, Tailwind CSS, Docker, GitHub Actions.

## Requirements

- Python 3.13
- [uv](https://docs.astral.sh/uv/)
- Docker Desktop (for the PostgreSQL development database)

## Local setup

Copy `.env.example` to `.env`, then install the locked environment and start
PostgreSQL:

```text
copy .env.example .env
uv sync --frozen
docker compose -f docker-compose-db.yaml up -d
uv run python manage.py migrate
```

Restore the tracked, cleaned 2014–2025 domain snapshot into an empty database:

```text
uv run python manage.py restore_bootstrap
```

The restore is atomic, validates all references and expected counts, and refuses
to run when any domain table already contains data. The snapshot restores 6
shows, 283 artists, 858 songs and 2,906 dated wins. It also creates 12 reviewed
legacy discrepancy issues and 33 rejected `legacy_undated` issues for the
aggregate-only Music Core 2016 history. Those issues remain as audit data, not
public dated wins. After the snapshot, Django registers SHOW K-POP separately
so the six original show IDs remain stable. A different JSON file may be supplied with
`--input`; local paths do not need to be committed.

Start the API with:

```text
uv run python manage.py runserver
```

Django also serves a minimal server-rendered view of leaderboards, artists and
wins for checking local data. The public Next.js frontend lives in
[`frontend/`](frontend/README.md).

## YouTube reference workflow

Win videos come from the offline operator tools and reach Django only through
reviewed, exported manifests. Follow the [video workflow](operator-tools/WORKFLOW.md).

## Result collection

Preview a single Korean show date before saving it.

```text
uv run python manage.py collect_results --show music-core --date 2026-12-12 --dry-run
uv run python manage.py collect_results --show music-core --date 2026-12-12
```

The collector checks the MBC Plus Show Champion chart and reporting from
Soompi and Sports Kyunghyang. Other primary charts require manual verification.
Untraced reports, translations of the same dispatch, Reddit leads and Wikipedia
alone cannot authorize a new award. Review open dates under
`/admin/main/wingap/?state=open`. An existing trophy is never replaced automatically.
Run without filters every 15 minutes after setting `RESULT_CUTOVER` to the first
Korean date to monitor. Delivery to YouTrack is a separate opt-in worker.

## Wikipedia synchronization

Synchronization runs sequentially through Wikimedia's Action API. It retries
transient failures, sends `maxlag`, checks the page revision before fetching
HTML, and treats the revision as the cache key. The default User-Agent is:

```text
KpopWins/0.1 (https://github.com/badmagick329/musicshowwins/issues)
```

The GitHub Issues page is the public contact channel for this User-Agent. The
default sync target is the current and previous calendar year across active
shows:

```text
uv run python manage.py sync_wikipedia
uv run python manage.py sync_wikipedia --year 2026 --show music-bank
uv run python manage.py sync_wikipedia --year 2024 --year 2025 --show inkigayo
uv run python manage.py sync_wikipedia --dry-run
uv run python manage.py sync_wikipedia --dry-run --format json
uv run python manage.py sync_wikipedia --dry-run --strict
uv run python manage.py approve_wikipedia_source --show music-bank --year 2026
```

Use repeatable `--year` and `--show` options for historical backfills (2014 or
later). `--format text` is the default human-readable report; `--format json`
writes a machine-readable report to stdout only. A complete page is validated
before it is applied atomically. Historical wins record source page and
revision provenance. Conflicting winners are quarantined as import issues, and
missing historical rows are reported but never deleted. Exact credited
collaboration names are kept as one artist.

Source table expansion is bounded before allocation: at most 64 columns and
colspan, 1,000 rowspan, and page totals of 10,000 actual rows, 250,000 expanded
cells and 500,000 work units (row traversal, carried spans, declared span area
and output width). Spans must be complete positive ASCII integers; overlapping
spans are rejected. A limit or malformed table fails the page as `INVALID_SOURCE`
with a useful error and applies no partial catalogue or provenance changes.

`--dry-run` does not write `ImportRun`, `SourcePage`, `ImportIssue`, revision or
domain data. Use it to review every proposed addition, conflict and missing
legacy win before a real sync. `--strict` exits unsuccessfully whenever source
failures or reconciliation work remains. New show/year sources are denied by
default; approve one explicitly with `approve_wikipedia_source` after reviewing
its dry-run report. A real sync reports unapproved pages without writing them.
Pass `--reviewed-revision <id>` with a single show and year to apply the
reviewed historical additions through December 11, 2026. The revision must
still match. SHOW K-POP admits only the eight exact reviewed launch rows
in `musicshowwins/main/data/show_k_pop_2026.json`. Later awards require
independent verification. Use `--revoke` to disable a previously approved
source. Music Core 2016 is a
known unavailable Wikipedia page; its original aggregate records are retained
as rejected audit issues and are not restored as dated wins.

## API

Browse the public archive at [kpopwins.info](https://kpopwins.info). The Django
catalogue, schema and documentation require a server-side GET with
`X-KpopWins-Internal-Key` set to `INTERNAL_API_SECRET`. Missing or incorrect
keys return JSON 403. Keep this secret out of browser code. The only public
API operation is submitting a correction, limited to five requests per hour
per client in each Django worker.

With `DEBUG=1`, direct loopback requests can omit the key even when a secret
is configured. This supports [Swagger](http://127.0.0.1:8000/api/docs/) and
the local operator workflow. An incorrect key still fails. The temporary
Django HTML pages are limited to direct loopback requests in debug mode.

```text
/api/v1/shows
/api/v1/artists
/api/v1/artists/{slug-or-id}
/api/v1/songs
/api/v1/songs/{id}
/api/v1/wins
/api/v1/episodes
/api/v1/leaderboards/artists
/api/v1/leaderboards/songs
/api/v1/sitemap
/api/v1/corrections   (POST)
/api/schema/
/api/docs/
```

Collection endpoints use page-number pagination (100 by default) and support
search, artist, song, show, year, date range, ordering, and leaderboard filters
where applicable.

### Public archive caching

The Next.js frontend caches catalogue GET responses for 24 hours under one
`public-archive` tag. Cache keys include the full URL, so pages, searches,
filters, pagination, and detail records are cached independently. Committed
result changes queue a refresh. A later non-dry run retries failed refreshes
without adding another win. After invalidation, the frontend immediately
warms the API responses used by the unfiltered home, artists, songs, wins, and
shows pages. The 24-hour lifetime is a fallback if an invalidation callback is
missed.

Refresh uses two authenticated requests to `/api/revalidate`: first
`?action=invalidate`, then `?action=warm`. Next applies tag invalidation at request
completion, so warming in that same request would expire the new entries.

Production must set the same `INTERNAL_API_SECRET` for Django and Next.js. Public
frontend cache misses carry `X-KpopWins-Public-Read: 1` and share a database-backed
budget of 600 GETs per fixed minute across workers and replicas. Cache hits
remain usable after exhaustion; rejected misses receive 429 with `Retry-After`.
Trusted private consumers and explicit warming omit that marker and bypass the
shared budget. Production must also set the same `CACHE_REVALIDATION_SECRET`
for both services, and configure Django's `CACHE_REVALIDATION_URL` to the frontend's
`/api/revalidate` endpoint. Public POSTs remain uncached and retain their
per-visitor throttling.

The frontend accepts POST only for corrections and caps their body at 32 KiB,
checking declared length before reading and actual stream bytes while reading.
Oversized requests return 413 without reaching Django.

## Checks

Tests use an isolated in-memory SQLite database; local development and deployed
instances use PostgreSQL.

```text
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run python manage.py check
uv run python manage.py makemigrations --check --dry-run
```

Frontend checks:

```text
cd frontend
pnpm install --frozen-lockfile
pnpm lint
pnpm typecheck
pnpm test
pnpm build
```

## Production image

The root `Dockerfile` builds one Linux AMD64 image containing the locked Django
environment, collected Django static files, Gunicorn, and the standalone Next.js
server with its Node.js runtime. The same immutable image can run either process:

```text
docker build --platform linux/amd64 --tag kpopwins:0123456789ab .
docker run --rm --env-file production.env kpopwins:0123456789ab gunicorn musicshowwins.wsgi:application --bind 0.0.0.0:8000
docker run --rm kpopwins:0123456789ab node /app/frontend/server.js
docker run --rm kpopwins:0123456789ab python --version
docker run --rm kpopwins:0123456789ab node --version
```

Production orchestration and host configuration are intentionally kept outside
version control. The public repository only defines and verifies the portable
application image.

The runtime defaults to `DEBUG=0` and refuses Django startup without a
non-development `SECRET_KEY`. Create `production.env` outside version control
with a randomly generated production secret, `ALLOWED_HOSTS`, `BASE_URL`,
`CSRF_TRUSTED_ORIGINS`, and the deployment's database settings. Configure the
shared API/cache secrets described above for both services. The build-only
static collection secret is never a runtime environment default. Local setup
uses the explicit `DEBUG=1` in `.env.example`.

CI actions use full commit pins and `contents: read`; uv is pinned to the same
exact version as the Docker build. To refresh them, review each publisher's
release notes and action inputs, resolve the release tag with
`git ls-remote https://github.com/<publisher>/<action>.git refs/tags/<version>`,
and verify the commit in that publisher's release before updating its SHA and
version comment. For an annotated tag, use its peeled commit (`^{}`). Update
both uv versions together. Run all CI jobs, including the production image's
missing-secret and configured-startup checks, before accepting a refresh.

Deployment orchestration runs migrations and synchronizes the committed
artist-moment content before starting the API. The content file declares each
moment's draft or published state and is authoritative for copy and citations;
omitted entries are not deleted. Cache refresh runs separately after the API and
frontend are healthy, and a refresh failure does not stop the application.
