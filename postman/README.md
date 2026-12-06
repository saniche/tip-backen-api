# Postman Integration Tests

Import `Talent-Intelligence-Platform.postman_collection.json` and
`Talent-Intelligence-Platform.local.postman_environment.json`, then run the collection in order
against a running local API and Keycloak. The collection generates a unique user email, creates
that user in Keycloak through the Admin API (dev admin `admin`/`admin`), gets a token from the
`job-process-dev` client and passes the token and resource identifiers along automatically. Start
Keycloak with `docker compose -f docker-compose.postman.yml up -d keycloak`. The `keycloak_*`
environment values must match the API's `KEYCLOAK_SERVER_URL`/realm, because the token issuer is
checked.

The `profile_fixture_path` environment variable must resolve to
`postman/fixtures/profile.txt` from the Postman or Newman working directory. Set it to an absolute
path when your client cannot resolve relative upload paths.

Run it from the repository root with Newman:

```powershell
newman run postman/Talent-Intelligence-Platform.postman_collection.json -e postman/Talent-Intelligence-Platform.local.postman_environment.json
```

for jobcontent variation use this

```powershell
 .\postman\multi-job-process.ps1
```

for single jobcontent variation use this

```powershell
 .\postman\single-job-process.ps1
```

and follow with

```powershell
newman run postman/Talent-Intelligence-Platform.postman_collection.json -e postman/Talent-Intelligence-Platform.local.postman_environment.json -d postings.json
```

some usefules variation
**Force a single URL source for the whole run**

```powershell
newman run collection.json -d postings.json --env-var "jobSource=indeed"
```

**Run only the first 5 postings**

```powershell
newman run collection.json -d postings.json -n 5
```

**Export results for CI**

```powershell
newman run collection.json -d postings.json -r cli,junit --reporter-junit-export results.xml
```

## Containerized CI

The `Postman E2E` GitHub Actions workflow runs the API, worker, PostgreSQL, Redis, and Newman in
Docker containers on pull requests and before deployment from `main`. Configure the repository's
`OPENAI_API_KEY` Actions secret; the collection runs real structured-processing requests and
therefore uses that OpenAI account. The workflow publishes test totals in the run summary and
uploads the JUnit XML report and Newman log as the `postman-results` artifact.
The Postman stack explicitly uses `PII_DETECTOR=code`; this best-effort mode does not provide
complete anonymization and must only be used with test data.

Run the same stack locally with Docker Compose:

```powershell
$env:OPENAI_API_KEY = "<your OpenAI API key>"
docker compose -f docker-compose.postman.yml up --build --wait api worker
docker compose -f docker-compose.postman.yml run --rm newman
docker compose -f docker-compose.postman.yml down --volumes --remove-orphans
```

The JUnit report and Newman log are written to `postman-results/`.

The collection includes successful and expected-failure checks for all requested operational,
authentication, profile, processing job, matching, and CV tailoring routes. The job-normalization
folder is a prerequisite that supplies a real job for successful matching tests. Matching requests
return `202 Accepted`; the collection polls the matching processing job before requesting report
results.

The profile folder creates a temporary second profile, updates the original by ID, checks that the
default is unchanged and that another user cannot edit it, then deletes the temporary profile so
subsequent folders use the original.

The current profile must expose `tagline` (a string, empty when the CV has none) and
`preferred_job_titles`. The update sets `tagline` from the `profile_tagline` environment variable, then
a PATCH clears it and checks that the other fields are unchanged.

Profile session, job normalization, matching, and CV tailoring status requests poll immediately, then
wait five seconds between up to 30 retries. This allows up to 2 minutes 30 seconds of waiting, plus
HTTP request time. If processing fails or is still in progress after the final retry, the collection
reports a failed test and clears the retry counter.

## Interests folder

The `Interests` folder runs after job normalization completes and covers interest management for the
setup job (see `specs/004-interest-management/contracts/api-v1.md`):

- Normalization automatically creates the submitter's interest, which `GET /jobs/interests` returns
  with the job header (`id`, `title`, `company`, `location`, `url`, `source`, `postingDate`).
- Listing filters (case-insensitive partial `title`, `company`, `location`), page size, a page beyond
  the last, the no-match empty page, and `422` for `limit=101` and `page=0`.
- Add (`201` with `created` or `existing`), duplicate add, unknown job (`404`), and removal (`204`,
  the job still exists, then `404` when already removed).
- Resubmitting the same job URL recreates a removed interest and never duplicates it.
- A second registered user sees none of the first user's interests, cannot remove them (`404`), and
  gets a separate interest on the same job.
- Unauthenticated list, add, and remove return `401`.

The `Cleanup` folder verifies the expected `404` for the setup job's already-removed interest. A
`409` for adding a job whose normalization has not completed is covered by the automated pytest
suite, not Postman, because the collection cannot create a job in that state.

## Application Journal folder

The `Application Journal` folder runs after `Interests` and covers job application tracking for the setup
job (see `specs/005-application-journal/contracts/api-v1.md`):

- **Creation & Atomic Interest Release**: `POST /applications` creates a journal entry for the normalized
  job initialized to `NotStarted` with initial history and automatically releases any matching interest.
  A follow-up check on `GET /jobs/interests` verifies the interest is no longer present.
- **Validation & Conflict Handling**: Duplicate creation returns `409 Conflict`; unknown job returns `404`;
  unauthenticated requests return `401`.
- **Listing, Filtering, & Pagination**: `GET /applications` tests default ordering (newest first),
  pagination metadata (`items`, `total`, `page`, `limit`, `totalPages`), case-insensitive partial filters
  (`title`, `company`, `location`), empty results on non-matching query, custom page size, page beyond last,
  and `422` validation for `limit > 100` and `page < 1`.
- **Retrieval & Partial Updates**: `GET /applications/{id}` retrieves the owned entry with full job header
  projection and history; `PATCH /applications/{id}` updates editable fields (`recruiterInfo`, `followUpDate`,
  `workAuthorizationDiscussed`, `notes`) while preserving history; empty update body or attempt to pass
  protected fields (`status`) returns `422`.
- **Status Transitions & History**: `PATCH /applications/{id}/status` appends an immutable history item
  and updates current status; repeating the same status is an idempotent no-op (no duplicate history appended);
  unsupported status returns `422`.
- **User Isolation**: A second registered user sees zero entries in their list, receives `404` when
  attempting to view, update fields, update status, or delete the first user's entry, and can independently
  create and delete their own journal entry for the same shared job.
- **Cleanup**: In the `Cleanup` folder, `DELETE /applications/{id}` verifies removal with `204`, missing
  entry removal with `404`, and confirms the underlying normalized job remains retrievable.

## Job normalization v2 checks

The `Setup: Job for matching` folder also verifies the v2 normalization contract:

- `Get job detail - normalized v2 contract success` checks flat `requirements`/`desirables`, typed
  `requirement_criteria`/`desirable_criteria` (category, `min_years`, `hard_constraint`), the model-written
  `summary` (not the raw posting) and the `seniority`, `employment_type`, `work_mode`, `posting_language` and
  `salary_details` metadata. Assertions are shape-based because the real model output varies.
- The `... search results page rejected` requests submit a multi-job search page and expect the processing job to
  fail with `Not a single job posting: <reason>`, the job to be `failed` and not matchable, then delete it.
