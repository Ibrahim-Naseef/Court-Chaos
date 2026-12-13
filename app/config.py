"""Settings are read from environment variables on every call, so tests can change them."""
import os
from dataclasses import dataclass
from pathlib import Path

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


def get_settings() -> Settings:
    provider = os.getenv("LLM_PROVIDER", "mock").strip().lower()
    jury = [m.strip() for m in os.getenv("JURY_MODELS", "").split(",") if m.strip()]
    fallbacks = [m.strip() for m in os.getenv("LLM_FALLBACK_MODELS", "").split(",") if m.strip()]
    if len(fallbacks) > 9:
        raise ValueError("LLM_FALLBACK_MODELS supports at most 9 alternate models.")
    return Settings(
        provider=provider,
        model=os.getenv("LLM_MODEL", "").strip() or DEFAULT_MODELS.get(provider, ""),
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        ollama_url=os.getenv("OLLAMA_URL", "http://localhost:11434").rstrip("/"),
        openai_base_url=os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/"),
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
    )
