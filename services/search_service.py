"""Web search service using the Exa API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from utils.logger import get_logger
from utils.retry import async_retry

logger = get_logger(__name__)


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str
    published_date: str = ""
    relevance_score: float = 0.0


class SearchService:
    """Async client for the Exa neural search API."""

    def __init__(self, api_key: str):
        self.api_key = api_key
        self.base_url = "https://api.exa.ai"
        self._client = httpx.AsyncClient(timeout=30.0)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    @async_retry(max_retries=3, base_delay=2.0)
    async def _post(self, path: str, payload: dict) -> dict:
        """POST to the Exa API and return the JSON body."""
        url = f"{self.base_url}{path}"
        headers = {
            "x-api-key": self.api_key,
            "Content-Type": "application/json",
        }
        logger.info("exa_request", path=path, query=payload.get("query", ""))
        resp = await self._client.post(url, json=payload, headers=headers)
        resp.raise_for_status()
        data = resp.json()
        logger.info("exa_response", path=path, num_results=len(data.get("results", [])))
        return data

    @staticmethod
    def _parse_results(data: dict) -> list[SearchResult]:
        """Convert raw Exa response into SearchResult objects."""
        results: list[SearchResult] = []
        for item in data.get("results", []):
            results.append(
                SearchResult(
                    title=item.get("title", ""),
                    url=item.get("url", ""),
                    snippet=item.get("text", ""),
                    published_date=item.get("publishedDate", ""),
                    relevance_score=item.get("score", 0.0),
                )
            )
        return results

    def _start_date(self, days_back: int) -> str:
        """Return an ISO-8601 date string *days_back* days ago."""
        dt = datetime.now(timezone.utc) - timedelta(days=days_back)
        return dt.strftime("%Y-%m-%dT00:00:00.000Z")

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def search(
        self,
        query: str,
        num_results: int = 5,
        days_back: int = 30,
    ) -> list[SearchResult]:
        """Run a neural search via Exa.

        Args:
            query: Natural-language search query.
            num_results: Maximum results to return.
            days_back: Only include content published within this window.

        Returns:
            List of SearchResult objects.
        """
        payload: dict = {
            "query": query,
            "numResults": num_results,
            "type": "neural",
            "useAutoprompt": True,
            "startPublishedDate": self._start_date(days_back),
            "contents": {
                "text": {"maxCharacters": 500},
            },
        }
        data = await self._post("/search", payload)
        return self._parse_results(data)

    async def search_coding_tips(self, topics: list[str]) -> list[SearchResult]:
        """Search for latest AI coding tips based on user's work topics.

        Args:
            topics: Keywords/topics extracted from the user's daily work.

        Returns:
            Deduplicated list of SearchResult objects.
        """
        queries = []
        for topic in topics[:3]:  # cap to avoid excessive per-chunk requests
            queries.append(f"Claude Code prompting tips {topic} {datetime.now().year}")
            queries.append(f"AI coding workflow optimization {topic}")
        queries.append("vibe coding best practices")

        seen_urls: set[str] = set()
        results: list[SearchResult] = []
        for q in queries:
            hits = await self.search(q, num_results=2, days_back=60)
            for hit in hits:
                if hit.url not in seen_urls:
                    seen_urls.add(hit.url)
                    results.append(hit)
        logger.info("search_coding_tips", topics=topics, total_results=len(results))
        return results

    async def search_latest_tools(self) -> list[SearchResult]:
        """Search for the latest AI coding tools and MCP servers."""
        queries = [
            f"Claude Code MCP server new {datetime.now().year}",
            "AI coding assistant tips tricks latest",
            "vibe coding productivity tools",
        ]
        seen_urls: set[str] = set()
        results: list[SearchResult] = []
        for q in queries:
            hits = await self.search(q, num_results=3, days_back=60)
            for hit in hits:
                if hit.url not in seen_urls:
                    seen_urls.add(hit.url)
                    results.append(hit)
        logger.info("search_latest_tools", total_results=len(results))
        return results

    async def close(self):
        """Shut down the underlying HTTP client."""
        await self._client.aclose()
