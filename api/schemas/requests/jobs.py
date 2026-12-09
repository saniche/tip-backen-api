from datetime import date

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, model_validator


class JobNormalizeRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "url": "https://jobs.example.com/123",
                "content": "Software Engineer role ...",
                "title": "Software Engineer",
                "company": "Example Co",
                "location": "Remote",
            }
        },
    )

    url: str = Field(description="Source URL for the job posting.", examples=["https://jobs.example.com/123"])
    content: str = Field(description="Raw job posting content to normalize.", examples=["Software Engineer role ..."])
    title: str | None = Field(
        default=None, description="Optional title supplied by the client.", examples=["Software Engineer"]
    )
    company: str | None = Field(
        default=None, description="Optional employer name supplied by the client.", examples=["Example Co"]
    )
    location: str | None = Field(
        default=None, description="Optional job location supplied by the client.", examples=["Remote"]
    )


class JobHeaderUpdate(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        populate_by_name=True,
        str_strip_whitespace=True,
        json_schema_extra={
            "example": {
                "title": "Senior Software Engineer",
                "company": "Example Co",
                "location": "Remote",
                "salary": "$100,000 CAD",
                "postingDate": "2026-10-01",
                "source": "CompanyWebsite",
            }
        },
    )

    title: str = Field(
        default=None, min_length=1, description="Corrected job title.", examples=["Senior Software Engineer"]
    )
    company: str | None = Field(
        default=None, description="Corrected employer name, or null to clear.", examples=["Example Co"]
    )
    location: str | None = Field(
        default=None, description="Corrected job location, or null to clear.", examples=["Remote"]
    )
    salary: str | None = Field(
        default=None, description="Corrected pay as written, or null to clear.", examples=["$100,000 CAD"]
    )
    posting_date: date | None = Field(
        default=None,
        validation_alias=AliasChoices("postingDate", "posting_date"),
        serialization_alias="postingDate",
        description="Corrected source posting date, or null to clear.",
        examples=["2026-10-01"],
    )
    source: str | None = Field(
        default=None, description="Corrected source board or employer, or null to clear.", examples=["CompanyWebsite"]
    )

    @model_validator(mode="after")
    def require_at_least_one_field(self):
        if not self.model_fields_set:
            raise ValueError("At least one header field must be provided")
        return self
