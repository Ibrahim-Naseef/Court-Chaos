from typing import Literal

from pydantic import BaseModel, Field, field_validator

Mode = Literal["Startup idea", "Career move", "Tech architecture", "Essay topic"]
Ruling = Literal["Proceed", "Proceed with conditions", "Do not proceed"]


class CaseIn(BaseModel):
    case: str
    context: str = ""
    mode: Mode = "Startup idea"


def _clean_list(values: list[str], limit: int = 400) -> list[str]:
    cleaned = [v.strip()[:limit] for v in values if isinstance(v, str) and v.strip()]
    if not cleaned:
        raise ValueError("list is empty")
    return cleaned


class Argument(BaseModel):
    points: list[str] = Field(min_length=1, max_length=6)

    @field_validator("points")
    @classmethod
    def _clean(cls, v):
        return _clean_list(v)


class ClaimList(BaseModel):
    claims: list[str] = Field(min_length=1, max_length=4)

    @field_validator("claims")
    @classmethod
    def _clean(cls, v):
        return _clean_list(v, 250)


class ClaimResult(BaseModel):
    status: Literal["verified", "unverified", "false"]
    note: str = ""


class CheckOut(BaseModel):
    results: list[ClaimResult]


class Claim(BaseModel):
    text: str
    status: Literal["verified", "unverified", "false"]
    note: str = ""


class VoteOut(BaseModel):
    vote: Literal["for", "against"]
    reason: str = ""


class Verdict(BaseModel):
    ruling: Ruling
    confidence: int = Field(ge=0, le=100)
    strongest_for: str
    strongest_against: str
    key_risks: list[str] = Field(min_length=1, max_length=6)
    next_steps: list[str] = Field(min_length=1, max_length=6)

    @field_validator("key_risks", "next_steps")
    @classmethod
    def _clean(cls, v):
        return _clean_list(v)
