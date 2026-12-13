"""One small client for Anthropic, OpenAI, Ollama and an offline mock."""
import asyncio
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


class _RetryClient(httpx.AsyncClient):
    """Briefly retries 502/503 responses and counts each outgoing request."""

    def __init__(self, *args, on_retry=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.on_retry = on_retry

    async def post(self, *args, **kwargs):
        for attempt in range(2):
            if attempt and self.on_retry:
                self.on_retry()
            r = await super().post(*args, **kwargs)
            if r.status_code not in (502, 503) or attempt == 1:
                return r
            try:
                wait = float(r.headers.get("retry-after", ""))
            except ValueError:
                wait = 1
            await asyncio.sleep(min(wait, 2) + 0.2)
        return r


class LLMClient:
    def __init__(self, settings: Settings):
        self.s = settings
        self.calls = 0
        self._models = list(dict.fromkeys(
            m for m in [settings.model, *settings.fallback_models] if m
        ))
        self._active_model = settings.model
        self._role_models: dict[str, str] = {}

    @property
    def model_name(self) -> str:
        return self._active_model or self.s.provider

    @staticmethod
    def _can_fallback(response: httpx.Response) -> bool:
        if response.status_code in (404, 429) or response.status_code >= 500:
            return True
        if response.status_code == 400:
            try:
                error = response.text.lower()
            except httpx.ResponseNotRead:
                return False
            unavailable = "model" in error and any(
                phrase in error for phrase in ("not found", "unavailable", "does not exist", "unsupported")
            )
            json_mode_unavailable = any(
                marker in error for marker in ("response_format", "json mode", "json_object")
            ) and any(phrase in error for phrase in ("not supported", "unsupported", "unavailable"))
            reasoning_unavailable = "reasoning" in error and any(
                phrase in error for phrase in ("not supported", "unsupported", "unavailable", "invalid")
            )
            return unavailable or json_mode_unavailable or reasoning_unavailable
        return False

    def _model_order(self, requested: str | None) -> list[str]:
        if not self._models:
            return [requested or self.s.model]
        start = requested or self._active_model or self.s.model or self._models[0]
        if start not in self._models:
            return [start, *self._models]
        index = self._models.index(start)
        return self._models[index:] + self._models[:index]

    def model_candidates(self, requested: str | None = None) -> list[str]:
        return self._model_order(requested)

    def model_for_role(self, role: str) -> str:
        return self._role_models.get(role, self.model_name)

    def _count_call(self) -> None:
        self.calls += 1
        if self.calls > self.s.max_llm_calls:
            raise LLMError("LLM call budget for this case was exceeded.")

    async def complete(self, role: str, system: str, user: str, temperature: float = 0.7,
                       max_tokens: int = 900, model: str | None = None) -> str:
        p = self.s.provider
        if p == "mock":
            self._count_call()
            return mock_reply(role)
        if p not in ("anthropic", "openai", "ollama"):
            raise LLMError(f"Unknown LLM_PROVIDER '{p}'. Use anthropic, openai, ollama or mock.")
        if p in ("anthropic", "openai") and not self.s.api_key:
            raise LLMError("LLM_API_KEY is not set.")
        models = self._model_order(model)
        try:
            async with _RetryClient(timeout=self.s.timeout, on_retry=self._count_call) as c:
                for candidate in models:
                    self._count_call()
                    if p == "anthropic":
                        r = await c.post(
                            "https://api.anthropic.com/v1/messages",
                            headers={"x-api-key": self.s.api_key, "anthropic-version": "2023-06-01"},
                            json={"model": candidate, "max_tokens": max_tokens, "temperature": temperature,
                                  "system": system, "messages": [{"role": "user", "content": user}]})
                    elif p == "openai":
                        payload = {
                            "model": candidate,
                            "temperature": temperature,
                            "max_tokens": max_tokens,
                            "response_format": {"type": "json_object"},
                            "messages": [{"role": "system", "content": system},
                                         {"role": "user", "content": user}],
                        }
                        if "openrouter.ai" in self.s.openai_base_url:
                            payload["reasoning"] = {"effort": "low", "exclude": True}
                        r = await c.post(
                            f"{self.s.openai_base_url}/chat/completions",
                            headers={"Authorization": f"Bearer {self.s.api_key}"},
                            json=payload)
                    else:
                        r = await c.post(
                            f"{self.s.ollama_url}/api/chat",
                            json={"model": candidate, "stream": False,
                                  "options": {"temperature": temperature},
                                  "messages": [{"role": "system", "content": system},
                                               {"role": "user", "content": user}]})

                    if self._can_fallback(r):
                        continue
                    r.raise_for_status()
                    if p == "anthropic":
                        content = "".join(b.get("text", "") for b in r.json().get("content", []))
                    elif p == "openai":
                        content = r.json()["choices"][0]["message"].get("content") or ""
                        if isinstance(content, list):
                            content = "".join(
                                part.get("text", "") for part in content if isinstance(part, dict)
                            )
                    else:
                        content = r.json()["message"]["content"] or ""
                    if not content:
                        continue
                    self._active_model = candidate
                    self._role_models[role] = candidate
                    return content
                raise LLMError(f"All {len(models)} configured models are unavailable or rate-limited.")
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            raise LLMError(f"{p} returned HTTP {code}. Check your key, model name and quota.") from e
        except (httpx.HTTPError, KeyError, ValueError) as e:
            raise LLMError(f"Could not reach {p} ({type(e).__name__}).") from e
