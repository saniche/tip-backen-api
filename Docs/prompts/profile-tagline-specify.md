# /speckit.specify input: Profile tagline and headline titles

> Paste everything below the line into `/speckit.specify`.
> Run this spec before `cv-tailoring-v2-specify.md`, which uses these fields.

---

Profile tagline and headline titles

CONTEXT
The profile builder (candidate_profile/profile_builder.py) extracts a UserProfile from the candidate's documents. The profile is stored as JSON in user_profiles.data, together with its language in user_profiles.output_language. Many CVs have two lines under the candidate's name:
- a headline: one or more job titles, for example "Senior .NET Developer | Software Engineer";
- a tagline: a short phrase, a list of the main stack, or both, usually under the titles or just before the summary. For example "Building reliable cloud services · C# · .NET · Azure".
The profile already has PreferredJobTitles, which will hold the headline titles; no separate headline field is added. The tagline is not captured today. CV tailoring needs both to build the tailored CV's header.

GOALS
1. The profile keeps the tagline when the candidate's documents contain one, and never invents it.
2. The headline titles found in the documents are kept in PreferredJobTitles, first and in their original order.
3. Clients can read and edit the tagline.

OUT OF SCOPE
How the tailored CV uses these fields (covered by the CV tailoring v2 spec). Changes to other profile fields.

USER SCENARIOS
- A CV with titles under the name and a tagline before the summary: the titles go first in PreferredJobTitles and the tagline is extracted.
- A CV with a tagline that is only a stack list ("C# · .NET · SQL · Azure"): it is extracted as is.
- A CV with neither: no tagline, and PreferredJobTitles is filled as today.
- A profile built from several documents, where they disagree.
- A document in French, with the profile built in English.
- A candidate edits or clears the tagline through the profile API.
- A profile created before this change is read, tailored and edited.

FUNCTIONAL REQUIREMENTS
- FR-001 When a document has a title line under the candidate's name, its titles are placed first in PreferredJobTitles, in their original order, without duplicates. Other source-supported preferred titles follow as today.
- FR-002 The profile has a Tagline: a single line of text, taken from the short phrase and/or stack list shown under the titles or just before the summary. It is filled only when a document contains one, and keeps its original form (a phrase, a stack list, or both).
- FR-003 The tagline is never merged into the summary, and the summary is never used to create a tagline.
- FR-004 Titles and the tagline phrase are written in the profile's output_language like the rest of the profile. Technology names and proper names are not translated.
- FR-005 When a profile is built from several documents, the tagline comes from the first document that contains one. [default]
- FR-006 The tagline is optional. Profiles created before this change read as having no tagline, without any data migration.
- FR-007 The profile read and edit endpoints return and accept the tagline. Clearing it is allowed.
- FR-008 The tagline is covered by the existing privacy layer like the rest of the profile.

DATA
- The profile is stored as JSON in user_profiles.data, so the new field needs no new column. A migration is added only if planning finds a table that stores profile fields as columns.
- Update the profile dataclass, the builder's output schema and prompt, serialization/deserialization, the API request and response schemas and openapi.json.

TESTS
- Unit tests for extraction (titles only, tagline only, both, neither, stack-list tagline, headline titles ordered first) using the fake LLM provider.
- Serialization tests, including old profiles without a tagline.
- Contract tests for the profile read and edit endpoints.
- Postman collection and environment updated for the new field, and the Postman CI run passes.

SUCCESS CRITERIA
- SC-001 For the fixture documents, the tagline is extracted exactly when present and empty when absent, and headline titles come first in PreferredJobTitles.
- SC-002 Existing profiles load, tailor and edit without errors.
- SC-003 Contract tests and the Postman run pass with the new field.

CONSTITUTION
The API change is additive and backward compatible (principle I). Contract and integration tests cover the profile endpoints and the LLM output (principles II and III).
