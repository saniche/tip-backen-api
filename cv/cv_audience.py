"""Who a tailored CV is written for.

Every CV is written for an unknown reader today, so it balances applicant tracking systems (ATS)
and human recruiters. The ATS-only and human-only variants are ready for a future `cv_type`
request option; only the API field and its storage are missing.
"""

import enum


class CvType(str, enum.Enum):
    BALANCED = "balanced"
    ATS = "ats"
    HUMAN = "human"


_ATS_RULES = (
    "use the posting's exact terms for skills and responsibilities wherever the profile truthfully supports them; "
    "write an acronym in full once with the acronym in brackets (for example 'Continuous Integration (CI)'); "
    "plain text only, no tables, columns, icons or decorative symbols; "
    "spread the posting's keywords naturally across the summary, skills and bullets"
)
_HUMAN_RULES = (
    "every bullet is easy to read in one pass and starts with an action verb; "
    "no keyword stuffing or repeated terms; the summary reads as a short, natural pitch"
)

AUDIENCE_INSTRUCTIONS: dict[CvType, str] = {
    CvType.BALANCED: (
        "Audience: weight the writing about 65% for ATS parsing and 35% for a human reader. "
        f"For the ATS: {_ATS_RULES}. For the human reader: {_HUMAN_RULES}."
    ),
    CvType.ATS: f"Audience: optimize for ATS parsing. {_ATS_RULES[0].upper()}{_ATS_RULES[1:]}.",
    CvType.HUMAN: f"Audience: optimize for a human recruiter. {_HUMAN_RULES[0].upper()}{_HUMAN_RULES[1:]}.",
}
