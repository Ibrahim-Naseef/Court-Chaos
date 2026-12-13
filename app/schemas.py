from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Mode = Literal["Startup idea", "Career move", "Tech architecture", "Essay topic"]
Ruling = Literal["Proceed", "Proceed with conditions", "Do not proceed"]


class CaseIn(BaseModel):
    case: str
    context: str = ""
    mode: Mode = "Startup idea"


class AuthIn(BaseModel):
    token: str = Field(min_length=1, max_length=512)


def _clean_list(values: list[str], limit: int = 400) -> list[str]:
    cleaned = [v.strip()[:limit] for v in values if isinstance(v, str) and v.strip()]
    if not cleaned:
        raise ValueError("list is empty")
    return cleaned


def _cut(v, n):
    return v[:n] if isinstance(v, list) else v


class Argument(BaseModel):
    points: list[str] = Field(min_length=1)

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, v):
        if isinstance(v, list):
            v = {"points": v}
        if isinstance(v, dict):
            v = dict(v)
            if "points" not in v:
                for key in ("arguments", "counterarguments", "reasons", "pros", "cons"):
                    if key in v:
                        v["points"] = v[key]
                        break
            points = v.get("points")
            if isinstance(points, str):
                v["points"] = [points]
            elif isinstance(points, list):
                v["points"] = [
                    next((item[key] for key in ("point", "argument", "reason", "text")
                          if key in item), item) if isinstance(item, dict) else item
                    for item in points
                ]
        return v

    @field_validator("points", mode="before")
    @classmethod
    def _trim(cls, v):
        return _cut(v, 6)

    @field_validator("points")
    @classmethod
    def _clean(cls, v):
        return _clean_list(v)


class ClaimItem(BaseModel):
    text: str = Field(min_length=1)
    query: str = ""

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, v):
        if isinstance(v, str):
            return {"text": v}
        if isinstance(v, dict):
            v = dict(v)
            if "text" not in v:
                for key in ("claim", "statement", "fact"):
                    if key in v:
                        v["text"] = v[key]
                        break
            if "query" not in v:
                for key in ("search_query", "q", "search"):
                    if key in v:
                        v["query"] = v[key]
                        break
        return v

    @field_validator("text", "query", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    def search_query(self) -> str:
        """A short web query; falls back to the first words of the claim if the model gave none."""
        q = (self.query or self.text).strip()
        return " ".join(q.split()[:12])[:120]


class ClaimList(BaseModel):
    claims: list[ClaimItem] = Field(min_length=1)

    @field_validator("claims", mode="before")
    @classmethod
    def _trim(cls, v):
        return _cut(v, 4)

    @field_validator("claims")
    @classmethod
    def _clean(cls, v):
        kept = [c.model_copy(update={"text": c.text[:250]}) for c in v if c.text]
        if not kept:
            raise ValueError("list is empty")
        return kept


_VERIFIED = {"verified", "true", "supported", "confirmed", "correct", "accurate", "valid"}
_FALSE = {"false", "contradicted", "incorrect", "refuted", "untrue", "wrong", "inaccurate", "debunked"}


def _norm_status(v) -> str:
    t = str(v).strip().lower()
    if t in _VERIFIED:
        return "verified"
    if t in _FALSE:
        return "false"
    return "unverified"


class ClaimResult(BaseModel):
    status: Literal["verified", "unverified", "false"]
    note: str = ""

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, d):
        if isinstance(d, str):
            d = {"status": d}
        if isinstance(d, dict):
            d = dict(d)
            d["status"] = _norm_status(d.get("status", d.get("verdict", d.get("result", ""))))
            d["note"] = str(d.get("note", d.get("reason", d.get("explanation", ""))))
        return d


class CheckOut(BaseModel):
    results: list[ClaimResult]

    @model_validator(mode="before")
    @classmethod
    def _coerce(cls, d):
        if isinstance(d, list):
            return {"results": d}
        if isinstance(d, dict) and "results" not in d:
            for k in ("claims", "checks", "verdicts", "items"):
                if isinstance(d.get(k), list):
                    return {"results": d[k]}
            if "status" in d:
                return {"results": [d]}
        return d


class Claim(BaseModel):
    text: str
    status: Literal["verified", "unverified", "false"]
    note: str = ""
    sources: list[str] = Field(default_factory=list)  # http(s) pages the fact-checker was shown


class VoteOut(BaseModel):
    vote: Literal["for", "against"]
    reason: str = ""

    @field_validator("vote", mode="before")
    @classmethod
    def _norm(cls, v):
        t = str(v).strip().lower().rstrip(".")
        if t in ("yes", "approve", "support", "proceed", "in favor", "in favour"):
            return "for"
        if t in ("no", "reject", "oppose", "do not proceed", "not for"):
            return "against"
        return t


class Verdict(BaseModel):
    ruling: Ruling
    confidence: int = Field(ge=0, le=100)
    strongest_for: str
    strongest_against: str
    key_risks: list[str] = Field(min_length=1)
    next_steps: list[str] = Field(min_length=1)

    @field_validator("ruling", mode="before")
    @classmethod
    def _ruling(cls, v):
        t = str(v).strip().lower().rstrip(".")
        for r in ("Proceed with conditions", "Do not proceed", "Proceed"):
            if t == r.lower():
                return r
        if "not" in t:
            return "Do not proceed"
        if "condition" in t:
            return "Proceed with conditions"
        if "proceed" in t:
            return "Proceed"
        return v

    @field_validator("confidence", mode="before")
    @classmethod
    def _conf(cls, v):
        if isinstance(v, str):
            v = v.strip().rstrip("%")
        try:
            n = float(v)
        except (TypeError, ValueError):
            return v
        if 0 < n < 1:
            n *= 100
        return max(0, min(100, int(round(n))))

    @field_validator("key_risks", "next_steps", mode="before")
    @classmethod
    def _trim(cls, v):
        return _cut(v, 6)

    @field_validator("key_risks", "next_steps")
    @classmethod
    def _clean(cls, v):
        return _clean_list(v)
