"""One small client for Anthropic, OpenAI, Ollama and an offline mock."""
import asyncio
import json
from dataclasses import dataclass

import httpx

from .config import LLMBackend, Settings


class LLMError(Exception):
    """Safe-to-show error message (never contains keys)."""


@dataclass(frozen=True)
class LLMTarget:
    backend: LLMBackend
    model: str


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
            {"text": "The problem described affects many businesses in this niche.", "query": "niche business problem prevalence"},
            {"text": "The target market is large enough to support a new product.", "query": "target market size"},
            {"text": "Existing competitors do not already solve this well.", "query": "existing competitors coverage"},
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
    """Briefly retries 429/502/503 responses (once, honouring Retry-After up to 5s) and counts each request."""

    RETRY_STATUS = (429, 502, 503)

    def __init__(self, *args, on_retry=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.on_retry = on_retry

    async def post(self, *args, **kwargs):
        for attempt in range(2):
            if attempt and self.on_retry:
                self.on_retry()
            r = await super().post(*args, **kwargs)
            if r.status_code not in self.RETRY_STATUS or attempt == 1:
                return r
            try:
                wait = float(r.headers.get("retry-after", ""))
            except ValueError:
                wait = 2.0 if r.status_code == 429 else 1.0
            await asyncio.sleep(min(max(wait, 0.0), 5.0) + 0.2)
        return r


class LLMClient:
    def __init__(self, settings: Settings):
        self.s = settings
        self.calls = 0
        self._primary = LLMBackend(
            provider=settings.provider,
            model=settings.model,
            api_key=settings.api_key,
            name=settings.provider,
            base_url=settings.openai_base_url,
            ollama_url=settings.ollama_url,
        )
        self._primary_models = list(dict.fromkeys(
            m for m in [settings.model, *settings.fallback_models] if m
        ))
        self._targets = [
            LLMTarget(self._primary, model) for model in self._primary_models
        ] + [
            LLMTarget(backend, backend.model) for backend in settings.fallback_backends
        ]
        self._active_target = self._targets[0] if self._targets else None
        self._role_targets: dict[str, LLMTarget] = {}
        self._failed: set[LLMTarget] = set()          # targets that failed during this trial
        self._no_json_mode: set[tuple[str, str]] = set()  # (base_url, model) that reject response_format

    @property
    def primary_models(self) -> list[str]:
        return list(self._primary_models)

    @property
    def degraded(self) -> bool:
        """True once any model/backend has failed in this trial (so callers should avoid fan-out retries)."""
        return bool(self._failed)

    def mark_failed(self, target) -> None:
        if isinstance(target, LLMTarget):
            self._failed.add(target)

    @property
    def model_name(self) -> str:
        return self._active_target.model if self._active_target else self.s.provider

    def model_candidates(self, requested: str | None = None, role: str | None = None) -> list[LLMTarget]:
        targets = list(self._targets)
        if requested:
            requested_target = LLMTarget(self._primary, requested)
            targets = [requested_target, *(target for target in targets if target != requested_target)]
        elif role:
            preferred = self._role_targets.get(role, self._active_target)
            if preferred in targets:
                index = targets.index(preferred)
                targets = targets[index:]
        targets = list(dict.fromkeys(targets))
        healthy = [t for t in targets if t not in self._failed]
        return healthy or targets  # if everything failed, still try them all

    def model_for_role(self, role: str) -> str:
        target = self._role_targets.get(role, self._active_target)
        return target.model if target else self.s.provider

    def _count_call(self) -> None:
        self.calls += 1
        if self.calls > self.s.max_llm_calls:
            raise LLMError("LLM call budget for this case was exceeded.")

    async def complete(self, role: str, system: str, user: str, temperature: float = 0.7,
                       max_tokens: int = 900, model: str | LLMTarget | None = None) -> str:
        if isinstance(model, LLMTarget):
            target = model
        elif model:
            target = LLMTarget(self._primary, model)
        else:
            target = self._role_targets.get(role, self._active_target)
            if target is None:
                target = LLMTarget(self._primary, self.s.model)
        backend, model_name = target.backend, target.model
        p = backend.provider
        if p == "mock":
            self._count_call()
            return mock_reply(role)
        if p not in ("anthropic", "openai", "ollama"):
            raise LLMError(f"Unknown LLM_PROVIDER '{p}'. Use anthropic, openai, ollama or mock.")
        if p in ("anthropic", "openai") and not backend.api_key:
            raise LLMError(f"API key is not configured for backend '{backend.name}'.")
        try:
            async with _RetryClient(timeout=self.s.timeout, on_retry=self._count_call) as c:
                self._count_call()
                if p == "anthropic":
                    r = await c.post(
                        "https://api.anthropic.com/v1/messages",
                        headers={"x-api-key": backend.api_key, "anthropic-version": "2023-06-01"},
                        json={"model": model_name, "max_tokens": max_tokens, "temperature": temperature,
                              "system": system, "messages": [{"role": "user", "content": user}]})
                elif p == "openai":
                    json_mode = (backend.base_url, model_name) not in self._no_json_mode
                    payload = {
                        "model": model_name,
                        "temperature": temperature,
                        "max_tokens": max_tokens,
                        "messages": [{"role": "system", "content": system},
                                     {"role": "user", "content": user}],
                    }
                    if json_mode:
                        payload["response_format"] = {"type": "json_object"}
                    if "openrouter.ai" in backend.base_url:
                        payload["reasoning"] = {"effort": "low", "exclude": True}
                    url = f"{backend.base_url}/chat/completions"
                    headers = {"Authorization": f"Bearer {backend.api_key}"}
                    r = await c.post(url, headers=headers, json=payload)
                    if r.status_code == 400 and json_mode:
                        # Some OpenAI-compatible models reject response_format: remember and retry without it.
                        self._no_json_mode.add((backend.base_url, model_name))
                        payload.pop("response_format", None)
                        self._count_call()
                        r = await c.post(url, headers=headers, json=payload)
                else:
                    r = await c.post(
                        f"{backend.ollama_url}/api/chat",
                        json={"model": model_name, "stream": False,
                              "options": {"temperature": temperature},
                              "messages": [{"role": "system", "content": system},
                                           {"role": "user", "content": user}]})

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
                if content:
                    self._active_target = target
                    self._role_targets[role] = target
                return content
        except httpx.HTTPStatusError as e:
            code = e.response.status_code
            raise LLMError(f"Backend '{backend.name}' returned HTTP {code}. Check its key, model and quota.") from e
        except (httpx.HTTPError, KeyError, ValueError) as e:
            raise LLMError(f"Could not reach backend '{backend.name}' ({type(e).__name__}).") from e
