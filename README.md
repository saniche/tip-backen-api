# Talent Intelligent Platform

Talent Intelligent Platform Backend API

## Local setup

Create a virtual environment, install dependencies, copy `.env.example` to `.env`, and set the
values there. The application loads `.env` automatically before importing authentication or database code:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
alembic upgrade head
uvicorn main:app --reload
```

Redis must be running at `REDIS_URL`. In a second terminal, using the same environment and database,
start the worker:

```powershell
python -m arq shared.worker.WorkerSettings
```

The API is rooted at `/api/v1`. Profile uploads accept PDF, DOCX, TXT, and Markdown files up to 10 MB.
Use Azure Blob Storage in deployed environments. When
`AZURE_STORAGE_CONNECTION_STRING=UseDevelopmentStorage=true`, local development stores documents
in the `.local-blobs` directory instead of connecting to an emulator. Set `LOCAL_BLOB_DIRECTORY`
to change the directory; all application processes must share the same location. This directory
contains user documents and should be protected and backed up appropriately.

### Dashboard summary and journal filters

`GET /api/v1/dashboard/summary` returns authenticated-user totals for applications, interests,
matching reports, tailoring requests, and active profiles. Application totals include a count for
every status and a `follow_ups_due` object with the full `count` and an `items` list. Items contain
`id`, `job_title`, nullable `company`, and `follow_up_date`; they are sorted by date then application
ID. Finished applications (`Closed`, `Rejected`, and `Accepted`) are excluded from due follow-ups.
Summary response fields use snake_case.

Pass `today=YYYY-MM-DD` for the user's local date; when omitted, the current UTC date is used.
`follow_up_limit` defaults to 5, must be at least 1, and is capped at 100. Matching reports and
tailoring requests include all statuses; tailoring requests include legacy CV requests. Deleted
profiles are excluded.

`GET /api/v1/applications` additionally accepts one `status` and inclusive `follow_up_from` and
`follow_up_to` dates (`YYYY-MM-DD`). These filters combine with existing job filters and pagination.
Entries without a follow-up date do not match a date filter. Invalid values or an inverted date
range return 422.

### Database configuration

PostgreSQL must be running and the database named in `DATABASE_URL` must already exist. The
application creates tables for development convenience, but it does not create the PostgreSQL
database itself. Create it before starting the server:

```powershell
psql -h localhost -U postgres -c "CREATE DATABASE \"jobprocess-db\";"
alembic upgrade head
uvicorn main:app --reload
```

For local development without PostgreSQL, use SQLite instead:

```dotenv
DATABASE_URL=sqlite+pysqlite:///./jobprocess.db
```

SQLite creates the database file automatically. For PostgreSQL, use a URL such as:

```dotenv
DATABASE_URL=postgresql+psycopg://postgres:password@localhost:5432/jobprocess-db
```

Special characters in PostgreSQL usernames or passwords must be URL-encoded. For example, `@`
becomes `%40`.

Existing databases must run `alembic upgrade head` after updating the application. This also repairs
older application status constraints that reject valid statuses such as `Rejected`.

### Environment variables

Copy `.env.example` to `.env`. The application loads `.env` automatically:

```powershell
Copy-Item .env.example .env
```

Required values include `DATABASE_URL` and the Keycloak settings (see **Authentication** below). Azure Blob Storage uses
`AZURE_STORAGE_CONNECTION_STRING` and `CV_BLOB_CONTAINER`. When using a real Azure account,
temporary download URLs also use `AZURE_STORAGE_ACCOUNT_NAME` and `AZURE_STORAGE_ACCOUNT_KEY`.
Never commit `.env` or expose these credentials; rotate any credential that has been shared.

### Authentication (Keycloak)

The API does not store passwords or issue tokens. Users sign in and register through
[Keycloak](https://www.keycloak.org/) (OIDC). The API only validates Keycloak RS256 access tokens
against the realm JWKS, checking the signature, `exp`, `iss` and `aud`.

| Variable | Default | Purpose |
|---|---|---|
| `KEYCLOAK_SERVER_URL` | `http://localhost:8080` | Keycloak base URL |
| `KEYCLOAK_REALM` | `job-process` | Realm name |
| `KEYCLOAK_AUDIENCE` | `job-process-api` | Required value in the token `aud` claim |
| `KEYCLOAK_ADMIN_ROLE` | `admin` | Realm or client role that maps to the platform `admin` role |
| `KEYCLOAK_ISSUER` | `<server>/realms/<realm>` | Override when the public issuer URL differs |
| `KEYCLOAK_JWKS_URL` | `<issuer>/protocol/openid-connect/certs` | Override for back-channel key fetches |
| `KEYCLOAK_JWKS_CACHE_SECONDS` | `3600` | How long signing keys are cached |

For the full step-by-step setup, dev users, front-end settings and troubleshooting, see
[Docs/keycloak-local-dev.md](Docs/keycloak-local-dev.md).

Start a local Keycloak with the development realm (clients `job-process-web` for the SPA with
PKCE and `job-process-dev` for password-grant testing, plus the dev users from
`keycloak/realm-export.json`):

```powershell
docker compose -f docker-compose.postman.yml up -d keycloak
```

Get a dev token and call the API:

```powershell
$token = (Invoke-RestMethod -Method Post -Uri http://localhost:8080/realms/job-process/protocol/openid-connect/token -Body @{ grant_type='password'; client_id='job-process-dev'; username='candidate@example.com'; password='DevPassword123!' }).access_token
Invoke-RestMethod -Uri http://localhost:8000/api/v1/auth/me -Headers @{ Authorization = "Bearer $token" }
```

The first authenticated request creates the local `users` row (`keycloak_sub`, email, names,
role and `last_login_at`) and later requests keep it in sync. Users that existed before the
migration are linked by **verified** email on their first Keycloak login. Their passwords are
not migrated, so they set a new one in Keycloak. The `job-process-dev` client and the dev users
are for local use only. Don't import them into production.

### Background processing

Profile extraction, job normalization, matching, CV tailoring and document tailoring run in ARQ
workers, not in the API process. Redis is required for new submissions. The API returns `503` if
the queue cannot be reached; it does not fall back to in-process execution. Successful submissions
retain their existing `202` response and can be polled through `/api/v1/processing-jobs/{id}`.

The database outbox stores committed work, and the worker periodically reconciles it with Redis.
Publication and database commits cannot be atomic: a timeout can return `503` even when work was
accepted or is subsequently recovered. There is no client idempotency key, so retrying such a
submission can create another operation. Monitor outbox and worker errors and investigate pending
or running jobs that do not progress.

`ARQ_MAX_ATTEMPTS` is the maximum total execution attempts, including the first; it defaults to 3
and accepts 1–3. Whole-job transient failures may be retried; permanent failures are exposed on
the processing job. Combined document tailoring retains partial results rather than retrying
individual failed documents. Delivery is at least once: a worker crash can repeat an AI call and
incur additional cost. After an abrupt worker loss, Redis can retain ARQ's in-progress marker for
up to `ARQ_JOB_TIMEOUT_SECONDS` plus ten seconds before another worker can resume the job.

The API and every worker must use the same persistent database and document storage. In-memory
SQLite is not supported by the worker. If using file-based SQLite locally, use the same absolute
database path and the same absolute `WORKER_LOCK_DIRECTORY` for all worker processes. When API
and worker run in separate containers with local file storage, mount the same directory at the
same `LOCAL_BLOB_DIRECTORY` in each container. Production should use PostgreSQL and Azure Blob
Storage. All processes for one environment must use the same `ARQ_QUEUE_NAME`; use a separate
queue name for each database or environment. Use a protected Redis connection, including
`rediss://` when TLS is required, and restrict Redis access to trusted services.

### Production worker rollout

The deployment workflow uses the external Compose configuration in `/opt/tip`. Before deploying,
configure a `worker` service there using the same image, environment, database, Redis connection,
and storage configuration as the `api` service, with a restart policy such as `unless-stopped`
and this command:

```text
python -m arq shared.worker.WorkerSettings
```

The workflow pulls both services, applies Alembic migrations, starts the API and worker, and checks
the API and worker health. Redis is already provisioned separately and is not modified by the
workflow. Drain existing in-process work before the first rollout: jobs started by the old API
are not in the new outbox and cannot be recovered by the new worker.

### OpenAI Responses API structured processing

Profile extraction, job normalization, matching, and CV tailoring use the OpenAI Python SDK's
Responses API and require `OPENAI_API_KEY`. OpenAI is the default structured LLM provider; each
operation may select a separate Structured Outputs-capable model, with `gpt-6-luna` as the default.
Reasoning effort is controlled by `OPENAI_REASONING_EFFORT` and defaults to `medium`:

```dotenv
OPENAI_API_KEY=...
OPENAI_PROFILE_BUILDER_MODEL=gpt-6-luna
OPENAI_JOB_NORMALIZER_MODEL=gpt-6-luna
OPENAI_JOB_MATCHING_MODEL=gpt-6-luna
OPENAI_CV_TAILORING_MODEL=gpt-6-luna
OPENAI_COVER_LETTER_TAILORING_MODEL=gpt-6-luna
OPENAI_REASONING_EFFORT=medium
OPENAI_TIMEOUT_SECONDS=60
```

Standard automated tests mock OpenAI calls and do not require an API key. Provider failures result
in a safe service error for matching or a failed processing job for profile, job, and CV workflows.

### Personal-information detection

Profile and CV processing uses best-effort local tokenization before sending text to an external
LLM, then restores recognized placeholders in the response. It is not guaranteed to detect every
identifier. City and province, employers, schools, roles, and skills are intentionally retained;
these values can still identify someone. Never rely on this as complete anonymization.
Placeholder mappings remain in memory for the call and are not intended for persistence.
If a response contains unresolved privacy placeholders and no warning collector is active,
processing fails instead of saving the incomplete response.

`PII_DETECTOR=code` uses local patterns and heuristics and is selected in `.env.example` for
development. The default, `PII_DETECTOR=gliner`, additionally calls the internal detector for
profile documents and style references; structured profile JSON uses code-based detection only.
When the detector is unavailable, affected document and style-reference calls fail rather than
send unprocessed text. Structured-only calls do not require the detector.

For a production Compose deployment with a `worker` service, include the separate
`docker-compose.pii.yml` overlay alongside the deployment's base configuration. It creates a
private internal network and does not publish a detector port. Only attach trusted worker services
to that network. The detector image downloads pinned model artifacts at build time and uses them
offline at runtime. It starts with a 2.5 GiB memory limit and two CPU threads; validate actual
memory, model behavior, and resource limits on the deployment host before production use.
OpenAI Responses requests use `store=False`; this does not by itself disable abuse-monitoring
retention.

Cover letters are validated as structured output, but generated claims are not automatically
fact-checked. A supplied style reference can trigger one length-adjustment retry; a remaining length
deviation is returned as a warning.

### Job normalization

`POST /api/v1/jobs/normalize` requires the posting URL and raw content. Optional client-provided
`title`, `company`, and `location` values are retained instead of being replaced by the LLM:

```http
POST /api/v1/jobs/normalize
Content-Type: application/json

{
  "url": "https://www.indeed.com/viewjob?jk=example",
  "content": "Software Engineer ...",
  "company": "Example Inc."
}
```

The asynchronous normalizer extracts title, company, location, salary, source, posting date, key
responsibilities, mandatory `requirements`, preferred `desirables`, technical stack, and
`additionals`. Missing text metadata is an empty string and missing list values are empty lists.
If the LLM cannot determine a posting date, the system stores the day before the UTC processing
date as a fallback. Source is normalized to `LinkedIn`, `Indeed`, `JobBank`,
`CompanyWebsite`, or `Other`; relative posting dates are resolved from the processing date only
when the posting states a clear relative date. The completed normalized fields are available from
`GET /api/v1/jobs/{job_id}`.

Profile sessions accept an optional `output_language` when created. It defaults to English and is
applied to every file in that session, even if the source resumes use another language:

```http
POST /api/v1/profile/sessions
Content-Type: application/json

{"output_language": "French"}
```

Each session builds a separate profile. The first successful file-processing job creates it; later
uploads to that session update the same profile without importing values from other profiles.
Files are merged in upload order (timestamp, then ID): the first populated scalar wins, and list
entries are combined with case- and whitespace-insensitive matching for strings and full-structure
matching for objects. Distinct object details remain separate. Existing user-edited fields, including
lists, remain authoritative. Each upload returns a processing job ID; poll
`GET /api/v1/processing-jobs/{processing_job_id}` and use its `result_id` to fetch the profile after
the job is done. If the session's profile has been deleted, further uploads return 409; create a
new session instead. Sessions created before the profile-session association migration remain
unlinked and create a new profile if processed again.

Uploaded documents are extraction sources, not templates: placeholders such as `{{FULL_NAME}}`
are not substituted with profile values.

Use `POST /api/v1/profile` with `{"data": {...}}` to create a profile, and
`PUT /api/v1/profile/{profile_id}` to merge edits into an existing profile. The update returns 404
for missing, deleted, or other users' profiles. `GET /api/v1/profile` returns the newest active
profile; updating an older profile does not make it the default.

Skill levels are `Expert`, `Advanced`, `Intermediate`, or `Beginner`, ordered from highest to
lowest. They are based only on experience duration and contributions supported by the resume;
skills without enough evidence for a level are omitted.

## Validation

```powershell
python -m pytest -q
python -m pytest -q tests/unit tests/contract tests/integration
alembic upgrade head
docker build -t job-process-api .
```

To include the separate-worker Redis integration tests, set `TEST_REDIS_URL` to an isolated Redis
database. Set `TEST_POSTGRES_URL` to a disposable PostgreSQL database to additionally exercise the
production locking path. The tests create and drop uniquely named PostgreSQL schemas.
