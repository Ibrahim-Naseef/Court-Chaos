"""One small client for Anthropic, OpenAI, Ollama and an offline mock."""
import json

import httpx

from .config import Settings


class LLMError(Exception):
    """Safe-to-show error message (never contains keys)."""


def mock_reply(role: str) -> str:
    if role == "defender":
        data = {"points": [
            "The pain point is real and measurable, so customers already feel it.",
            "You can build a first version yourself, which keeps early costs low.",
            "A narrow niche lets a small team out-focus large, generic competitors.",
        ]}
    elif role == "prosecutor":
        data = {"points": [
            "Buyers in this space rely on trust and referrals, which take time to earn.",
            "Bundled features in incumbent tools may already cover most of the need.",
            "A short runway leaves little room for a slow sales cycle.",
        ]}
    elif role == "claims":
        data = {"claims": [
            "The problem described affects many businesses in this niche.",
            "The target market is large enough to support a new product.",
            "Existing competitors do not already solve this well.",
        ]}
    elif role == "claim_check":
        data = {"results": [
            {"status": "verified", "note": "Widely documented."},
            {"status": "unverified", "note": "No reliable source found."},
            {"status": "unverified", "note": "Competitor coverage could not be confirmed."},
        ]}
    elif role.startswith("juror"):
        persona = role.split(":", 1)[1] if ":" in role else ""
        against = persona == "skeptic"
        data = {"vote": "against" if against else "for",
                "reason": "Execution and sales risk outweigh the upside." if against
                else "The upside justifies a careful attempt."}
    elif role == "judge":
        data = {
            "ruling": "Proceed with conditions", "confidence": 64,
            "strongest_for": "The problem is real and you can build the first version yourself.",
            "strongest_against": "Distribution is hard and incumbents may already bundle the feature.",
            "key_risks": ["Customer acquisition", "Short runway", "Bundled competitors"],
            "next_steps": ["Pre-sell to five real customers first.",
                           "Extend your runway before committing fully.",
                           "Find one niche the incumbents ignore."],
        }
    elif role == "eval_judge":
        data = {"balance": 4, "groundedness": 4, "comment": "mock score"}
    else:
        data = {}
    return json.dumps(data)


class LLMClient:
    def __init__(self, settings: Settings):
        self.s = settings
        self.calls = 0

    @property
    def model_name(self) -> str:
        return self.s.model or self.s.provider

    async def complete(self, role: str, system: str, user: str, temperature: float = 0.7,
                       max_tokens: int = 900, model: str | None = None) -> str:
        self.calls += 1
        if self.calls > self.s.max_llm_calls:
            raise LLMError("LLM call budget for this case was exceeded.")
        p = self.s.provider
        if p == "mock":
            return mock_reply(role)
        if p not in ("anthropic", "openai", "ollama"):
            raise LLMError(f"Unknown LLM_PROVIDER '{p}'. Use anthropic, openai, ollama or mock.")
        if p in ("anthropic", "openai") and not self.s.api_key:
            raise LLMError("LLM_API_KEY is not set.")
        model = model or self.s.model
        try:
            async with httpx.AsyncClient(timeout=self.s.timeout) as c:
                if p == "anthropic":
                    r = await c.post(
                        "https://api.anthropic.com/v1/messages",
                        headers={"x-api-key": self.s.api_key, "anthropic-version": "2023-06-01"},
                        json={"model": model, "max_tokens": max_tokens, "temperature": temperature,
                              "system": system, "messages": [{"role": "user", "content": user}]})
                    r.raise_for_status()
                    return "".join(b.get("text", "") for b in r.json().get("content", []))
                if p == "openai":
                    r = await c.post(
                        "https://api.openai.com/v1/chat/completions",
                        headers={"Authorization": f"Bearer {self.s.api_key}"},
                        json={"model": model, "temperature": temperature, "max_tokens": max_tokens,
                              "messages": [{"role": "system", "content": system},
                                           {"role": "user", "content": user}]})
                    r.raise_for_status()
                    return r.json()["choices"][0]["message"]["content"] or ""
                r = await c.post(
                    f"{self.s.ollama_url}/api/chat",
                    json={"model": model, "stream": False, "options": {"temperature": temperature},
                          "messages": [{"role": "system", "content": system},
                                       {"role": "user", "content": user}]})
                r.raise_for_status()
                return r.json()["message"]["content"]
        except httpx.HTTPStatusError as e:
            raise LLMError(f"{p} returned HTTP {e.response.status_code}. Check your key, model name and quota.") from e
        except (httpx.HTTPError, KeyError, ValueError) as e:
            raise LLMError(f"Could not reach {p} ({type(e).__name__}).") from e
