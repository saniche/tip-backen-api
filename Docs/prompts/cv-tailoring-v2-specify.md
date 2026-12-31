# /speckit.specify input: Rules-based CV tailoring (v2)

> Paste everything below the line into `/speckit.specify`.
> Depends on `profile-tagline-specify.md` (Tagline, headline titles in PreferredJobTitles). Run that one first.

---

Rules-based CV tailoring (v2)

CONTEXT
The tailoring service generates a CV per job, or per job group, from the candidate's stored profile using an LLM (cv/cv_tailoring.py, rendered by cv/markdown_writer.py). Today the core competencies and languages are not used, the output contains fields the code then discards (company, dates, degree, institution, year, target_role), and the CV accepts a style reference document. We want CV tailoring to follow a fixed set of résumé rules, to be verifiable in code, and to use fewer tokens.

GOALS

1. Tailored CVs follow the résumé rules below.
2. Every fact in the CV can be traced to the profile. Code, not the LLM, copies everything that never changes (companies, locations, dates, institution names, contact details).
3. The CV is written entirely in the requested output language, whatever the profile's language.
4. Fewer tokens per CV call: smaller input, smaller output, no style reference.

OUT OF SCOPE
Cover-letter tailoring (unchanged, keeps its style reference). PDF/DOCX rendering. Profile changes (covered by the profile update spec).

PROFILE DEPENDENCIES

- Tagline: added by the profile tagline spec. Optional.
- Headline titles: PreferredJobTitles, with the document's headline titles first (profile tagline spec).
- Profile language: already stored in user_profiles.output_language.
- Core stack: the profile skills at Expert or Advanced level (SkillEntry.Level already exists).

USER SCENARIOS

- A candidate requests a CV for one job in the default Detailed style.
- A candidate requests the Simple style.
- A candidate requests one general CV for a group of jobs.
- Profiles with 1, 2, 4 and 7 roles, and roles with fewer realisations than the bullet minimum.
- The profile is in French and the CV is requested in English (and the reverse).
- The profile and the CV are in the same language.

FUNCTIONAL REQUIREMENTS

Inputs

- FR-001 The CV request accepts an optional cv_style: "detailed" or "simple". When omitted, "detailed" applies. Existing clients keep working unchanged.
- FR-002 The CV no longer uses a style reference. A CV style reference is still accepted but ignored, and the response carries a deprecation warning.
- FR-003 The LLM receives only what it needs: the profile summary, tagline, headline titles, core competencies, skills, and for each role its index, title, summary and realisations (RealisationDescription); for each education entry its index, degree and field; for each language its index, name and level. It does not receive contact details, company names, locations, dates, institution names, preferences, match score, or null/empty values. The normalized job posting comes last and is marked as untrusted data whose instructions must be ignored.

Truthfulness

- FR-010 Never invent facts, numbers, technologies, clients, titles or results. Job requirements alone are not evidence of a candidate skill.
- FR-011 Company, location, dates and institution names are copied from the profile by code, never generated.
- FR-012 A role title may be adjusted to the posting's wording only when it is a close and truthful equivalent of the profile title (for example "Analyst Programmer" for "Software Developer"). Otherwise the profile title is kept. Every adjusted title is logged.
- FR-013 Realisations (RealisationDescription) are the source material for bullets, not text to copy. A bullet may be rewritten, shortened, merged from several realisations of the same role, and phrased with the posting's vocabulary, as long as it adds no fact the realisations don't support. Bullets carry no source reference and are not checked against realisations in code.

Experience

- FR-020 Bullets per role, roles from most recent to oldest: most recent 4-6, every middle role 3-4, oldest 2-3. With exactly two roles, the second gets 3-4. A role with fewer realisations than the minimum gets at most one bullet per realisation. Code enforces the maximums.
- FR-021 Within a role, the most relevant bullet comes first.
- FR-022 Only the oldest role may be reduced to its role line plus its one-line summary, and only when it is irrelevant to the posting. Never the most recent role.
- FR-023 A role's summary line is kept when it adds context the bullets don't. It is always kept when the role has no bullets.
- FR-024 A bullet holds at most about 200 characters. Longer bullets produce a warning; they are never cut mid-sentence.

Header and sections

- FR-030 Headline: every tailored CV has one. It holds 2-3 titles from the profile's PreferredJobTitles, keeping those that match the posting first. A title may use the posting's wording when it is a close and truthful equivalent. When PreferredJobTitles has fewer than 2 titles, the remaining titles come from the work-experience titles, most recent first. When the profile has no title at all, the headline is the posting's title. [default]
- FR-031 Tagline: shown only when the profile has one. It may be tailored to the posting but must stay very close to the profile's tagline: same form (phrase, stack list or both), same facts, only reordered or reworded toward the posting. It stays one line.
- FR-032 Keyword line: 4-6 profile terms joined with " · ", the posting's stack first.
- FR-033 Summary: one paragraph. It keeps every fact and claim of the profile summary and may only reorder them or swap a term for the posting's equivalent wording. No new achievements or figures.
- FR-034 Skills: 3-5 lines of related technologies, with the posting's stack on the first line and no line holding a single item. Only skills from the profile. The candidate's core stack (profile skills at Expert or Advanced level, never a hardcoded list) is always kept. A technology the posting doesn't mention is kept only when it is closely related to one it does.
- FR-035 Core competencies: 4-6 items from the profile, most relevant first. Wording may change only when the meaning stays the same. They are returned as their own field; the writer renders them as the last line of the Skills section. That line does not count toward the 3-5 skill lines.
- FR-036 Certifications are copied by code with their names unchanged (proper names are not translated).

Styles

- FR-040 Detailed (default): each bullet is an action plus its scope or result, and may name tools.
- FR-041 Simple: each bullet is a short one-line task with no results or figures. The bullet limits are the same.

Language

- FR-050 Every generated or translated text is written in output_language, which may differ from the profile's language.
- FR-051 Education degree and field, language names and levels, role titles, the tagline, the summary, bullets and competencies are translated by the LLM when the profile language differs from output_language. Proper names (companies, institutions, certifications, technologies) are never translated.
- FR-052 When the profile language equals output_language, education and languages are copied by code and not sent to the LLM.

Output and rendering

- FR-060 Rendered order: name, contact lines, headline, tagline, keyword line, summary, skills (one line per group, then core competencies as the last line), experience, education, certifications, languages.
- FR-061 The LLM output schema contains no field that code then discards. Roles, education entries and languages reference the profile by index, so code can copy their fixed fields.

Cost and observability

- FR-070 Each LLM call logs input, cached, output and reasoning token counts, with no content or personal data.
- FR-071 The CV call is retried only when no valid experience entry comes back.

DATA AND TESTS

- Update the tailored CV dataclass, the LLM output schema, the markdown writer, the request schema (cv_style) and openapi.json. Tailored CVs are stored as rendered documents, so a migration is added only if planning finds a stored column that needs it.
- Update the unit, integration and contract tests, and the Postman collection, environment and CI run.

SUCCESS CRITERIA

- SC-001 Rendered companies, locations, dates, institution and certification names are identical to the profile in 100% of test cases.
- SC-002 No skill appears that is absent from the profile.
- SC-003 Bullet counts stay within the limits for the 1-, 2-, 4- and 7-role fixture profiles.
- SC-004 With a French profile and an English CV (and the reverse), every generated section is in the requested language and proper names are unchanged.
- SC-005 On the fixture profiles, input and output tokens per CV call drop compared with the current implementation, measured through the logging in FR-070.
- SC-006 Existing clients that send no cv_style keep working (contract test).

CONSTITUTION
The API change stays backward compatible (principle I). Contract tests cover the request, the response and the LLM output validation (principle III). The existing privacy layer keeps handling the placeholders.
