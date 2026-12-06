from pydantic import BaseModel, ConfigDict, Field, field_validator

DATA_DESCRIPTION_SUFFIX = (
    " `tagline` is an optional single line (short phrase and/or main stack); send an empty string or null "
    "to clear it. `preferred_job_titles` lists the headline titles first."
)


def _normalize_tagline(data: dict | None) -> dict | None:
    if not data or "tagline" not in data:
        return data
    value = data["tagline"]
    if isinstance(value, dict) and "value" in value:
        value = value["value"]
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError("tagline must be a string or null")
    return {**data, "tagline": " ".join(value.split())}


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "data": {
                    "summary": "Python engineer",
                    "tagline": "Building reliable APIs · Python · FastAPI",
                    "preferred_job_titles": ["Backend Engineer", "Python Developer"],
                },
                "output_language": "English",
            }
        },
    )

    data: dict = Field(
        description="Profile data to save." + DATA_DESCRIPTION_SUFFIX,
        examples=[{"summary": "Python engineer", "tagline": "Python · FastAPI", "skills": ["Python"]}],
    )
    output_language: str = Field(
        default="English", description="Language used for profile content.", examples=["English"]
    )
    label: str | None = Field(
        default=None, max_length=100, description="Optional display label.", examples=["Engineering profile"]
    )

    @field_validator("data")
    @classmethod
    def _tagline(cls, value: dict) -> dict:
        return _normalize_tagline(value)


class ProfileSessionCreate(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {"output_language": "French"}})

    output_language: str = Field(
        default="English", description="Language used to extract and merge profile content.", examples=["French"]
    )


class ProfilePatch(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "example": {
                "data": {"summary": "Updated summary", "tagline": "Building reliable APIs · Python · FastAPI"},
                "label": "Engineering profile",
            }
        },
    )

    data: dict | None = Field(
        default=None,
        description="Profile fields to update; omitted fields remain unchanged." + DATA_DESCRIPTION_SUFFIX,
        examples=[{"summary": "Updated summary", "tagline": ""}],
    )
    output_language: str | None = Field(
        default=None, description="Updated profile output language.", examples=["English"]
    )
    label: str | None = Field(
        default=None, max_length=100, description="Optional display label.", examples=["Engineering profile"]
    )

    @field_validator("data")
    @classmethod
    def _tagline(cls, value: dict | None) -> dict | None:
        return _normalize_tagline(value)
