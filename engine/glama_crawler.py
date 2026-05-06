"""Minimal Glama candidate crawler for compact MCP measurement."""

import logging
import time
from datetime import datetime

import requests


class GlamaCrawler:
    """Fetch MCP server candidates from Glama's public API."""

    api_base = "https://glama.ai/api/mcp/v1"

    def __init__(self, config_path=None):
        self.logger = logging.getLogger(__name__)

    def _api_request(self, endpoint: str, params: dict | None = None) -> dict | None:
        url = f"{self.api_base}/{endpoint}"
        try:
            response = requests.get(
                url,
                headers={"Accept": "application/json"},
                params=params,
                timeout=20,
            )
            response.raise_for_status()
            return response.json()
        except requests.RequestException as exc:
            self.logger.error("Glama API request failed: %s", exc)
            return None

    def fetch_all_servers(self, limit: int | None = None, max_pages: int | None = None, delay: float = 0.1) -> list:
        """Fetch Glama server candidates with GitHub URLs when available."""
        all_servers = []
        params = {"first": 100}
        page_count = 0
        after = None

        while True:
            if limit is not None and len(all_servers) >= limit:
                break
            if max_pages is not None and page_count >= max_pages:
                break

            if after:
                params["after"] = after
            else:
                params.pop("after", None)

            data = self._api_request("servers", params)
            if not data or "servers" not in data or "pageInfo" not in data:
                break

            page_count += 1
            servers = data.get("servers") or []
            for server in servers:
                repository = server.get("repository") or {}
                server["github_url"] = repository.get("url") or server.get("github_url") or ""
                server["source"] = "glama"
                server["crawled_at"] = datetime.now().isoformat()
                all_servers.append(server)
                if limit is not None and len(all_servers) >= limit:
                    break

            page_info = data.get("pageInfo") or {}
            if not page_info.get("hasNextPage"):
                break

            after = page_info.get("endCursor")
            if delay > 0:
                time.sleep(delay)

        return all_servers[:limit] if limit is not None else all_servers
