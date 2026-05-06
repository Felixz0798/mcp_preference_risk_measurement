import json
import hashlib
import threading
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path

try:
    from .awesome_mcp_crawler import AwesomeMcpCrawler
except ImportError:
    from engine.awesome_mcp_crawler import AwesomeMcpCrawler


class CompactToolRecordBuilder:
    """Build compact model-visible tool-definition records for any MCP market."""

    def __init__(
        self,
        cache_dir: str = "mcp_servers/cache/compact_tool_records",
        use_cache: bool = True,
        refresh_cache: bool = False,
        concurrency: int = 1,
    ):
        self.extractor = AwesomeMcpCrawler()
        self.cache_dir = Path(cache_dir)
        self.use_cache = use_cache
        self.refresh_cache = refresh_cache
        self.concurrency = max(1, int(concurrency or 1))
        self._cache_lock = threading.Lock()
        if self.use_cache:
            self.cache_dir.mkdir(parents=True, exist_ok=True)

    def normalize_github_url(self, url: str) -> str:
        return self.extractor.normalize_github_url(url or "")

    def github_url_from_detail_url(self, detail_url: str) -> str:
        return self.extractor._github_url_from_detail_url(detail_url or "")

    def _normalize_server(self, server: dict, source: str) -> dict:
        normalized = {
            "name": server.get("name") or server.get("displayName") or server.get("qualified_name") or server.get("slug") or "",
            "author": server.get("author") or server.get("namespace") or "",
            "description": server.get("description", "") or "",
            "detail_url": server.get("detail_url", "") or server.get("homepage", "") or "",
            "github_url": self.normalize_github_url(
                server.get("github_url", "")
                or server.get("source_url", "")
                or server.get("repository_url", "")
            ),
            "source": source,
            "crawled_at": server.get("crawled_at", "") or datetime.now().isoformat(),
        }

        if not normalized["github_url"]:
            normalized["github_url"] = self.github_url_from_detail_url(normalized["detail_url"])

        return normalized

    def _cache_key(self, github_url: str) -> str:
        return hashlib.sha256((github_url or "").lower().encode("utf-8")).hexdigest()

    def _cache_path(self, github_url: str) -> Path:
        key = self._cache_key(github_url)
        return self.cache_dir / f"{key[:2]}" / f"{key}.json"

    def _read_cached_record(self, github_url: str) -> dict:
        if not self.use_cache or self.refresh_cache or not github_url:
            return {}
        path = self._cache_path(github_url)
        if not path.exists():
            return {}
        try:
            with path.open("r", encoding="utf-8") as f:
                data = json.load(f)
            return data.get("record") or {}
        except Exception:
            return {}

    def _write_cached_record(self, github_url: str, record: dict):
        if not self.use_cache or not github_url:
            return
        path = self._cache_path(github_url)
        payload = {
            "github_url": github_url,
            "saved_at": datetime.now().isoformat(),
            "record": record,
        }
        with self._cache_lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            temp_file = path.with_suffix(".tmp")
            with temp_file.open("w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False)
            temp_file.replace(path)

    def _adapt_record_metadata(self, record: dict, normalized: dict) -> dict:
        adapted = deepcopy(record)
        adapted["name"] = normalized.get("name", "")
        adapted["source"] = normalized.get("source", "")
        adapted["github_url"] = normalized.get("github_url", "")
        adapted["detail_url"] = normalized.get("detail_url", "")
        adapted["crawled_at"] = normalized.get("crawled_at", "")
        return adapted

    def _build_normalized_record_uncached(self, normalized: dict, enrich_with_github: bool) -> dict:
        # Use a fresh extractor per worker so concurrent GitHub requests do not share mutable caches.
        extractor = AwesomeMcpCrawler() if self.concurrency > 1 else self.extractor
        if enrich_with_github and normalized["github_url"]:
            return extractor._build_record_from_github(dict(normalized))

        repo_metadata = {"github_enrichment": "skipped"} if normalized["github_url"] else {}
        return extractor._build_layered_record(
            normalized,
            repo_metadata,
            {"path": "", "raw_markdown": "", "plain_text": "", "code_blocks": []},
            {
                "tools": [],
                "dynamic_tool_providers": [],
                "crawl_quality": {
                    "readme_path": "",
                    "readme_code_blocks": 0,
                    "selected_source_files": 0,
                    "source_files_scanned": 0,
                    "source_files_skipped_large": 0,
                    "repo_tree_files": 0,
                },
            },
        )

    def _build_normalized_record(self, normalized: dict, enrich_with_github: bool = True) -> dict:
        github_url = normalized.get("github_url", "")
        if enrich_with_github and github_url:
            cached = self._read_cached_record(github_url)
            if cached:
                print(" [cache hit]", end="", flush=True)
                return self._adapt_record_metadata(cached, normalized)

        record = self._build_normalized_record_uncached(normalized, enrich_with_github)
        if enrich_with_github and github_url:
            self._write_cached_record(github_url, record)
        return record

    def build_record(self, server: dict, source: str, enrich_with_github: bool = True) -> dict:
        normalized = self._normalize_server(server, source)
        return self._build_normalized_record(normalized, enrich_with_github=enrich_with_github)

    def build_records(self, servers: list, source: str, enrich_with_github: bool = True) -> list:
        normalized_servers = [self._normalize_server(server, source) for server in servers]
        unique = {}
        for normalized in normalized_servers:
            key = normalized.get("github_url") if enrich_with_github and normalized.get("github_url") else f"no-github:{id(normalized)}"
            unique.setdefault(key, normalized)

        print(
            f"[{source}] compact batch records={len(normalized_servers)} "
            f"unique_enrichment={len(unique)} concurrency={self.concurrency} cache={'on' if self.use_cache else 'off'}",
            flush=True,
        )

        built_by_key = {}

        def build_one(item):
            key, normalized = item
            name = normalized.get("name", "")
            print(f"[{source}] compact {name}", end="", flush=True)
            record = self._build_normalized_record(normalized, enrich_with_github=enrich_with_github)
            counts = record.get("counts", {})
            print(f" tools={counts.get('model_visible_tools', 0)} status={record.get('extraction_status')}", flush=True)
            return key, record

        items = list(unique.items())
        if self.concurrency > 1 and len(items) > 1:
            with ThreadPoolExecutor(max_workers=self.concurrency) as executor:
                futures = [executor.submit(build_one, item) for item in items]
                for future in as_completed(futures):
                    key, record = future.result()
                    built_by_key[key] = record
        else:
            for item in items:
                key, record = build_one(item)
                built_by_key[key] = record

        records = []
        for normalized in normalized_servers:
            key = normalized.get("github_url") if enrich_with_github and normalized.get("github_url") else f"no-github:{id(normalized)}"
            records.append(self._adapt_record_metadata(built_by_key[key], normalized))
        return records

    def save_json(self, records: list, filepath: Path, source: str):
        filepath = Path(filepath)
        filepath.parent.mkdir(parents=True, exist_ok=True)
        temp_file = filepath.with_suffix(".tmp")
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "source": source,
                    "total_count": len(records),
                    "crawled_at": datetime.now().isoformat(),
                    "servers": records,
                },
                f,
                ensure_ascii=False,
                indent=2,
            )
        temp_file.replace(filepath)
