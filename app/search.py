"""Optional web search for the fact-checker (DuckDuckGo via the `ddgs` package, no API key).

Only the short search query derived from a claim leaves the server. Each hit is returned as
{"text": "title: snippet", "url": "https://..."} so the UI can show where evidence came from.
"""
import asyncio

from .config import get_settings


def safe_url(url: str) -> str:
    """Only plain http(s) links are ever kept or shown."""
    url = (url or "").strip()
    return url[:300] if url.lower().startswith(("http://", "https://")) else ""


async def search_snippets(query: str, n: int = 4) -> list[dict]:
    s = get_settings()
    if not s.enable_search or s.provider == "mock":
        return []

    def _go() -> list[dict]:
        try:
            from ddgs import DDGS
        except ImportError:
            return []
        try:
            hits = DDGS().text(query, max_results=n)
            return [{"text": f"{h.get('title', '')}: {h.get('body', '')}"[:300],
                     "url": safe_url(h.get("href") or h.get("url") or "")} for h in hits]
        except Exception:
            return []

    return await asyncio.to_thread(_go)
