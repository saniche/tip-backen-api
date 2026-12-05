# Prompt: integrate TIP job normalization v2 in tip-web-client

Paste everything below the line into your coding agent, opened in the `tip-web-client` repository.

---

You are working in `tip-web-client`, the web front end of the Talent Intelligence Platform (TIP).
The backend (`job-process-api`) changed the job normalization contract. Your job is to adapt the
client. **Start in planning mode: explore the code, then present a plan and wait for my approval
before changing any file.**

## What changed in the API

Only one endpoint changed its response: `GET /api/v1/jobs/{id}`. `POST /api/v1/jobs/normalize`,
the job lists (`/jobs`, `/jobs/normalized`, `/jobs/interests`), matching, CV and applications are
unchanged. TIP serves every profession (nursing, finance, trades, tech...), so the UI must not
assume a software job.

### `GET /api/v1/jobs/{id}` - before

```json
{
  "summary": "<the full raw posting text that was submitted>",
  "requirements": ["Python"]  /* or, for older jobs: {"qualifications": ["BSc"], "skills": ["Python"]} */,
  "desirables": ["FastAPI"]   /* or {"qualifications": [], "skills": []} */
}
```

### `GET /api/v1/jobs/{id}` - after

```json
{
  "summary": "2-3 sentence summary written by the model, or null for jobs normalized before v2",
  "requirements": ["Registration with the CNO", "2+ years of acute care experience"],
  "desirables": ["Bilingual (English/French)"],
  "requirement_criteria": [
    {"text": "Registration with the CNO", "category": "certification_licence", "min_years": null, "hard_constraint": true},
    {"text": "2+ years of acute care experience", "category": "experience", "min_years": 2, "hard_constraint": false}
  ],
  "desirable_criteria": [
    {"text": "Bilingual (English/French)", "category": "language", "min_years": null, "hard_constraint": false}
  ],
  "salary_details": {"min": 45, "max": 52, "currency": "CAD", "period": "hour"},
  "posting_language": "en",
  "seniority": "intermediate",
  "employment_type": "full_time",
  "work_mode": "onsite"
}
```

All other existing fields (`id`, `url`, `title`, `company`, `location`, `salary`, `source`,
`posting_date`, `key_responsibilities`, `tools_and_technologies`, `additionals`, `status`,
`submitter_id`, `created_at`, `has_write_access`, `is_interested`, `is_tracked`) are unchanged.

Field rules:
- `requirements` / `desirables`: **always** `string[]` now (never the `{qualifications, skills}` object).
- `requirement_criteria` / `desirable_criteria`: same order and same texts as the flat lists.
  - `category`: `education | certification_licence | experience | skill | language | work_authorization | clearance | availability | other`.
  - `min_years`: integer 1-40 or `null`.
  - `hard_constraint`: `true` = mandatory, not meeting it disqualifies. Always `false` in `desirable_criteria`.
  - Jobs normalized before v2 have `category: "other"` and `hard_constraint: false` (except old
    `qualifications`, which come back as `hard_constraint: true`).
- `salary_details`: object or `null`. `period`: `hour | day | week | month | year | unspecified`.
  `salary` (raw text) is still returned; prefer `salary_details` when present.
- `seniority`: `intern | junior | intermediate | senior | lead | manager | director | executive | unspecified`.
- `employment_type`: `full_time | part_time | contract | temporary | internship | freelance | unspecified`.
- `work_mode`: `onsite | hybrid | remote | unspecified`.
- `posting_language`: ISO 639-1 code (`en`, `fr`...).
- New metadata fields are `null` for jobs normalized before v2.
- `summary` **no longer contains the raw posting**. The raw text is not returned by the API.

### Processing job errors

`GET /api/v1/processing-jobs/{id}` can now fail with
`error: "Not a single job posting: <reason>"` when the submitted page is a search-results page,
an expired ad or not a job posting at all. The job itself gets `status: "failed"`. Other
failures still return `"Job normalization failed"`.

## Tasks

1. **Explore first.** Find the API client / generated types, the job model(s), the job detail
   page or panel, every component that reads `summary`, `requirements` or `desirables`
   (including any code reading `.qualifications` / `.skills`), the normalization submit + polling
   flow, and the existing tests. List them in your plan.
2. **Types.** Update the job detail type: `requirements: string[]`, `desirables: string[]`,
   add `JobCriterion`, `SalaryDetails` and the enum string unions above. If types are generated
   from OpenAPI, regenerate from the backend's `openapi.json` instead of hand-editing.
3. **Remove the legacy object shape.** Delete code paths that read `requirements.qualifications`
   or `requirements.skills`; the API no longer returns that shape.
4. **Job detail UI.**
   - Summary: render `summary` as a short paragraph; when it is `null` show a neutral
     placeholder (e.g. "No summary available - re-submit the posting to refresh it") and a link
     to the original `url`. Do not try to render the raw posting.
   - Requirements: render from `requirement_criteria`. Mark `hard_constraint` items as
     "Mandatory"; show `min_years` as "N+ years" when present; optionally group or label by
     `category` with human-readable, translatable labels. Desirables: same, without the
     mandatory badge.
   - Metadata chips: seniority, employment type, work mode, posting language. Hide a chip when the
     value is `null` or `"unspecified"`.
   - Salary: format `salary_details` (e.g. "45-52 CAD / hour", single value when min = max,
     locale-aware numbers); fall back to the raw `salary` string.
   - All new labels go through the existing i18n mechanism (English and French).
5. **Normalization feedback.** When polling a normalization processing job ends with an `error`
   starting with `"Not a single job posting:"`, show the reason to the user as a clear,
   actionable message ("This page doesn't look like a single job posting: ..."), distinct from
   the generic failure message. Make sure failed jobs are not offered for matching or tailoring.
6. **Tests.** Update fixtures/mocks to the new shape and add tests for: criteria rendering
   (mandatory badge, years, category label), `summary: null`, a legacy job (criteria with
   `category: "other"`, metadata `null`), salary formatting variants, and the "not a single job
   posting" error message.

## Constraints

- Do not change any backend file.
- Keep the change minimal and consistent with the existing component, styling and state patterns.
- No profession-specific wording or icons (no "tech stack" assumptions).
- Accessibility: badges need text, not color alone.

## Acceptance criteria

- The app builds, lints and all tests pass.
- A v2 job shows summary, typed requirements with mandatory badges and years, metadata chips and
  formatted salary.
- A pre-v2 job (summary `null`, legacy criteria, `null` metadata) renders without errors or empty
  chips.
- Submitting a search-results page shows the specific rejection reason.
- No remaining reference to `requirements.qualifications` / `requirements.skills`.

Deliver the plan first: the files you will change, the type changes, the UI changes per
component, and the tests you will add or update.
