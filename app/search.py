"""Optional web search for the fact-checker (DuckDuckGo via the `ddgs` package, no API key)."""
import asyncio

from .config import get_settings


async def search_snippets(query: str, n: int = 3) -> list[str]:
    s = get_settings()
    if not s.enable_search or s.provider == "mock":
        return []

    def _go() -> list[str]:
        try:
            from ddgs import DDGS
        except ImportError:
            return []
        try:
            hits = DDGS().text(query, max_results=n)
            return [f"{h.get('title', '')}: {h.get('body', '')}"[:300] for h in hits]
        except Exception:
            return []

    return await asyncio.to_thread(_go)
