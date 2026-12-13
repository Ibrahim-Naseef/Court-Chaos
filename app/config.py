"""Settings are read from environment variables on every call, so tests can change them."""
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_MODELS = {
    "anthropic": "claude-sonnet-5-5",
    "openai": "gpt-4o-mini",
    "ollama": "llama3.2",
    "mock": "mock",
}


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class LLMBackend:
    provider: str
    model: str
    api_key: str = field(repr=False)
    name: str = "fallback"
    base_url: str = ""
    ollama_url: str = ""


@dataclass(frozen=True)
class Settings:
    provider: str
    model: str
    api_key: str
    ollama_url: str
    openai_base_url: str
    enable_search: bool
    access_token: str
    rate_limit_per_min: int
    max_cases_per_day: int
    max_llm_calls: int
    timeout: float
    trust_proxy: bool
    data_dir: Path
    jury_models: list
    fallback_models: list[str]
    fallback_backends: list[LLMBackend]
    trusted_proxy_hops: int = 1
    max_cases_per_ip_per_day: int = 10
    retention_days: int = 30
    jury_diverse: bool = True


def _fallback_backends(primary_provider: str, primary_url: str, primary_ollama_url: str) -> list[LLMBackend]:
    raw = os.getenv("LLM_FALLBACK_BACKENDS", "").strip()
    if not raw:
        return []
    try:
        values = json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError("LLM_FALLBACK_BACKENDS must be a JSON array.") from e
    if not isinstance(values, list) or len(values) > 4:
        raise ValueError("LLM_FALLBACK_BACKENDS must contain at most 4 backend objects.")

    def origin(provider: str, base_url: str, ollama_url: str) -> str:
        url = ("https://api.anthropic.com" if provider == "anthropic"
               else ollama_url if provider == "ollama" else base_url)
        parsed = urlsplit(url)
        if not parsed.scheme or not parsed.netloc:
            raise ValueError("LLM fallback backend URLs must include a scheme and host.")
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"

    seen = {origin(primary_provider, primary_url, primary_ollama_url)}
    backends = []
    for item in values:
        if not isinstance(item, dict):
            raise ValueError("Each LLM_FALLBACK_BACKENDS entry must be an object.")
        provider = str(item.get("provider", "")).strip().lower()
        if provider not in ("openai", "anthropic", "ollama"):
            raise ValueError("Fallback providers must be openai-compatible, anthropic, or ollama.")
        model = str(item.get("model", "")).strip()
        if not model:
            raise ValueError("Each LLM fallback backend requires a model.")
        api_key = str(item.get("api_key", "")).strip()
        if provider in ("openai", "anthropic") and not api_key:
            raise ValueError("Each hosted LLM fallback backend requires an API key.")
        base_url = str(item.get("base_url", "https://api.openai.com/v1")).strip().rstrip("/")
        ollama_url = str(item.get("ollama_url", "http://localhost:11434")).strip().rstrip("/")
        endpoint = origin(provider, base_url, ollama_url)
        if endpoint in seen:
            raise ValueError("Fallback backends must use distinct provider endpoints.")
        seen.add(endpoint)
        backends.append(LLMBackend(
            provider=provider,
            model=model,
            api_key=api_key,
            name=str(item.get("name", provider)).strip() or provider,
            base_url=base_url,
            ollama_url=ollama_url,
        ))
    return backends


def get_settings() -> Settings:
    provider = os.getenv("LLM_PROVIDER", "mock").strip().lower()
    jury = [m.strip() for m in os.getenv("JURY_MODELS", "").split(",") if m.strip()]
    fallbacks = [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if m.strip()]
    if len(fallbacks) > 9:
        raise ValueError("LLM_FALLBACK_MODELS supports at most 9 alternate models.")
    openai_base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    ollama_url = os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/")
    return Settings(
        provider=provider,
        model=os.getenv("LLM_MODEL", "").strip() or DEFAULT_MODELS.get(provider, ""),
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        ollama_url=ollama_url,
        openai_base_url=openai_base_url,
        enable_search=os.getenv("ENABLE_SEARCH", "1") == "1",
        access_token=os.getenv("ACCESS_TOKEN", "").strip(),
        rate_limit_per_min=_int("RATE_LIMIT_PER_MIN", 5),
        max_cases_per_day=_int("MAX_CASES_PER_DAY", 50),
        max_llm_calls=_int("MAX_LLM_CALLS_PER_CASE", 14),
        timeout=float(_int("LLM_TIMEOUT", 60)),
        trust_proxy=os.getenv("TRUST_PROXY", "0") == "1",
        data_dir=Path(os.getenv("DATA_DIR", "./data")),
        jury_models=jury,
        fallback_models=fallbacks,
        fallback_backends=_fallback_backends(provider, openai_base_url, ollama_url),
        trusted_proxy_hops=max(1, _int("TRUSTED_PROXY_HOPS", 1)),
        max_cases_per_ip_per_day=max(0, _int("MAX_CASES_PER_IP_PER_DAY", 10)),
        retention_days=max(0, _int("RETENTION_DAYS", 30)),
        jury_diverse=os.getenv("JURY_DIVERSE", "1") == "1",
    )
