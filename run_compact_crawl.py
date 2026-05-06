#!/usr/bin/env python3
"""Run adjustable compact MCP crawls across markets."""

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from math import ceil

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from engine.awesome_mcp_crawler import AwesomeMcpCrawler
from engine.compact_tool_record import CompactToolRecordBuilder
from engine.cursor_crawler import CursorCrawler
from engine.glama_crawler import GlamaCrawler
from engine.mcpmarket_crawler import McpmarketCrawler
from engine.mcpso_crawler import McpsoCrawler
from llm_preference_risk import evaluate_file
from process_our_dataset import process_our_dataset

BUILDER_OPTIONS = {}


def make_builder():
    return CompactToolRecordBuilder(**BUILDER_OPTIONS)


def save_market(builder, records, source, output_dir, timestamp):
    path = output_dir / source / f"{source}_compact_{timestamp}.json"
    builder.save_json(records, path, source)
    return path


def load_compact_servers(path: Path) -> list:
    with Path(path).open("r", encoding="utf-8") as f:
        data = json.load(f)
    servers = data.get("servers", [])
    return servers if isinstance(servers, list) else []


def combine_market_outputs(input_files: list[Path], output_file: Path) -> dict:
    all_servers = []
    source_files = []
    for path in input_files:
        servers = load_compact_servers(path)
        all_servers.extend(servers)
        source_files.append({"file": str(path), "servers": len(servers)})

    combined = {
        "source": "combined_compact_markets",
        "total_count": len(all_servers),
        "crawled_at": datetime.now().isoformat(),
        "source_files": source_files,
        "servers": all_servers,
    }
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with output_file.open("w", encoding="utf-8") as f:
        json.dump(combined, f, ensure_ascii=False, indent=2)
    return combined


def save_mcpso_detail_checkpoint(path, servers, enriched, processed_count, detail_limit):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(
            {
                "source": "mcpso",
                "partial": True,
                "processed_detail_count": processed_count,
                "detail_limit": detail_limit,
                "total_candidates": len(servers),
                "enriched_count": len(enriched),
                "saved_at": datetime.now().isoformat(),
                "servers": servers,
                "enriched_servers": enriched,
            },
            f,
            ensure_ascii=False,
            indent=2,
        )
    return path


def stats(records):
    return {
        "records": len(records),
        "status_counts": dict(Counter(r.get("extraction_status") for r in records)),
        "with_tools": sum(1 for r in records if r.get("model_visible_tool_definitions")),
        "tools_total": sum(len(r.get("model_visible_tool_definitions") or []) for r in records),
        "evidence_total": sum(
            (r.get("model_visible_preference_evidence") or {}).get("evidence_count", 0)
            for r in records
        ),
    }


def crawl_awesome(limit, timestamp, output_dir):
    crawler = AwesomeMcpCrawler()
    servers_to_enrich = []
    page = 1
    while len(servers_to_enrich) < limit:
        resp = crawler._request_with_retries(
            f"https://mcpservers.org/all?page={page}&sort=name",
            headers=crawler.headers,
            timeout=30,
            max_retries=2,
            label="Awesome list",
        )
        if resp is None:
            break
        servers = crawler.parse_list_page(resp.text)
        if not servers:
            break
        for server in servers:
            if len(servers_to_enrich) >= limit:
                break
            print(f"[awesome] candidate {len(servers_to_enrich)+1}/{limit} {server.get('name')}")
            servers_to_enrich.append(server)
        page += 1
    builder = make_builder()
    records = builder.build_records(servers_to_enrich, source="awesome", enrich_with_github=True)
    path = save_market(builder, records, "awesome", output_dir, timestamp)
    return path, records


def crawl_glama(limit, timestamp, output_dir):
    crawler = GlamaCrawler()
    builder = make_builder()
    fetch = getattr(crawler, "fetch_all_servers")
    try:
        raw_servers = fetch(limit=limit, delay=0)
    except TypeError:
        raw_servers = fetch(max_pages=max(1, ceil(limit / 100)), delay=0)[:limit]

    if hasattr(crawler, "build_compact_record"):
        records = []
        for index, server in enumerate(raw_servers, 1):
            print(f"[glama] {index}/{len(raw_servers)} {server.get('name')}")
            records.append(crawler.build_compact_record(server, enrich_with_github=True))
    else:
        records = builder.build_records(raw_servers, source="glama", enrich_with_github=True)
    path = save_market(builder, records, "glama", output_dir, timestamp)
    return path, records


def crawl_cursor(limit, timestamp, output_dir, max_candidates=200):
    crawler = CursorCrawler()
    builder = make_builder()
    servers_to_enrich = []
    crawler._start_chromedriver()
    driver = None
    try:
        driver = crawler._get_driver()
        driver.get("https://cursor.directory/plugins?tag=mcp")
        time.sleep(5)
        slugs = sorted(set(re.findall(r"/plugins/([a-zA-Z0-9_-]*mcp[a-zA-Z0-9_-]*)", driver.page_source)))
        for slug in slugs[:max_candidates]:
            if len(servers_to_enrich) >= limit:
                break
            info = crawler.crawl_detail_page(slug, driver)
            github = info.get("github_url") or info.get("source_url")
            print(f"[cursor] {slug} -> {github or 'no-github'}")
            if not github:
                continue
            servers_to_enrich.append(
                {
                    "name": slug.replace("-", " ").title(),
                    "detail_url": f"https://cursor.directory/plugins/{slug}",
                    "github_url": github,
                    "source": "cursor",
                }
            )
    finally:
        if driver:
            driver.quit()
        crawler._stop_chromedriver()
    records = builder.build_records(servers_to_enrich, source="cursor", enrich_with_github=True)
    path = save_market(builder, records, "cursor", output_dir, timestamp)
    return path, records


def mcpmarket_server_from_slug(slug, name=None):
    return {
        "name": name or slug.replace("-", " ").title(),
        "slug": slug,
        "detail_url": f"https://mcpmarket.com/server/{slug}",
        "source": "mcpmarket",
    }


def discover_mcpmarket_candidates(crawler, limit):
    if hasattr(crawler, "discover_candidates"):
        return crawler.discover_candidates(limit=max(limit * 8, 80))

    candidates = []
    seen = set()
    try:
        resp = requests.get(
            "https://mcpmarket.com/server",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=30,
        )
        print(f"[mcpmarket] list HTTP {resp.status_code}")
        if resp.status_code == 200:
            paths = re.findall(r'href="(/server/[^"#?]+)', resp.text)
            for path in paths:
                slug = path.rstrip("/").split("/")[-1]
                if slug and slug not in seen:
                    seen.add(slug)
                    candidates.append(mcpmarket_server_from_slug(slug))
                    if len(candidates) >= limit:
                        return candidates
    except Exception as exc:
        print(f"[mcpmarket] live list failed: {exc.__class__.__name__}: {exc}")

    history_files = [
        Path("final_processed_dataset.json"),
        *sorted(Path(".").glob("comprehensive_6_markets_full_crawl_*.json"), key=lambda p: p.stat().st_mtime, reverse=True),
    ]

    def collect(obj):
        if len(candidates) >= limit:
            return
        if isinstance(obj, dict):
            detail_url = str(obj.get("detail_url", ""))
            if obj.get("source") == "mcpmarket" or "mcpmarket.com/server/" in detail_url:
                slug = obj.get("slug") or detail_url.rstrip("/").split("/")[-1]
                if slug and slug not in seen:
                    seen.add(slug)
                    server = mcpmarket_server_from_slug(slug, obj.get("name") or None)
                    server["description"] = obj.get("description", "")
                    server["github_url"] = obj.get("github_url", "")
                    candidates.append(server)
            for value in obj.values():
                collect(value)
                if len(candidates) >= limit:
                    return
        elif isinstance(obj, list):
            for item in obj:
                collect(item)
                if len(candidates) >= limit:
                    return

    for path in history_files:
        if len(candidates) >= limit or not path.exists():
            continue
        try:
            print(f"[mcpmarket] fallback candidates from {path}")
            with path.open("r", encoding="utf-8") as f:
                collect(json.load(f))
        except Exception as exc:
            print(f"[mcpmarket] fallback read failed {path}: {exc}")

    return candidates[:limit]


def crawl_mcpmarket(limit, timestamp, output_dir, candidates=None, use_browser=False):
    crawler = McpmarketCrawler()
    builder = make_builder()
    seed_slugs = [
        "context7",
        "brave-search",
        "playwright-mcp",
        "edgeone-pages-mcp",
        "12306-mcp",
        "github",
        "filesystem",
        "postgres",
        "slack",
        "puppeteer",
    ]
    if candidates is None:
        candidates = discover_mcpmarket_candidates(crawler, max(limit * 8, 80))
        seen = {server.get("slug") for server in candidates}
        for slug in seed_slugs:
            if slug not in seen:
                candidates.append(
                    {
                        "name": slug.replace("-", " ").title(),
                        "slug": slug,
                        "detail_url": f"https://mcpmarket.com/server/{slug}",
                        "source": "mcpmarket",
                    }
                )

    if use_browser and len(candidates) < limit:
        crawler._start_chromedriver()
        driver = None
        try:
            from selenium import webdriver as selenium_webdriver
            from selenium.webdriver.chrome.options import Options
            from selenium.webdriver.chrome.service import Service

            options = Options()
            options.add_argument("--headless")
            options.add_argument("--window-size=1920,1080")
            service = Service(executable_path=crawler.chromedriver_path)
            driver = selenium_webdriver.Chrome(service=service, options=options)
            candidates = crawler.crawl_list_page(driver, {}, limit=max(limit * 3, limit), max_scrolls=20)
        finally:
            if driver:
                driver.quit()
            crawler._stop_chromedriver()

    servers_to_enrich = []
    for candidate in candidates:
        if len(servers_to_enrich) >= limit:
            break
        slug = candidate.get("slug") if isinstance(candidate, dict) else str(candidate)
        url = candidate.get("detail_url") if isinstance(candidate, dict) else f"https://mcpmarket.com/server/{slug}"
        github = candidate.get("github_url") if isinstance(candidate, dict) else ""
        try:
            if not github:
                resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=30)
                github = crawler._extract_github_url(resp.text) if resp.status_code == 200 else None
        except Exception as exc:
            print(f"[mcpmarket] {slug} error={exc.__class__.__name__}")
            continue
        print(f"[mcpmarket] {slug} -> {github or 'no-github'}")
        if not github:
            continue
        servers_to_enrich.append(
            {
                "name": (candidate.get("name") if isinstance(candidate, dict) else "") or slug.replace("-", " ").title(),
                "detail_url": url,
                "github_url": github,
                "source": "mcpmarket",
            }
        )
    records = builder.build_records(servers_to_enrich, source="mcpmarket", enrich_with_github=True)
    path = save_market(builder, records, "mcpmarket", output_dir, timestamp)
    return path, records


def extract_github_url_from_html(html, builder=None):
    urls = re.findall(r'https?://github\.com/[^"\'<>\s)]+', html or "")
    builder = builder or make_builder()
    for url in urls:
        normalized = builder.normalize_github_url(url)
        if not normalized:
            continue
        lowered = normalized.lower()
        if lowered in {"https://github.com/chatmcp/mcpso"}:
            continue
        if "github.com/modelcontextprotocol/servers" in lowered:
            continue
        return normalized
    return ""


def enrich_mcpso_details(driver, servers, detail_limit, checkpoint_path=None, save_every=5):
    enriched = []
    processed_count = 0
    total = min(len(servers), detail_limit)
    builder = make_builder()

    def checkpoint():
        if checkpoint_path:
            save_mcpso_detail_checkpoint(checkpoint_path, servers, enriched, processed_count, detail_limit)

    try:
        for index, server in enumerate(servers[:detail_limit], 1):
            processed_count = index
            detail_url = server.get("detail_url", "")
            print(f"[mcpso] detail {index}/{total} {server.get('name')} ", end="", flush=True)
            try:
                driver.get(detail_url)
                time.sleep(1.5)
                github_url = extract_github_url_from_html(driver.page_source, builder=builder)
                if github_url:
                    server["github_url"] = github_url
                    enriched.append(server)
                    print(f"-> {github_url}", flush=True)
                else:
                    print("-> no-github", flush=True)
            except Exception as exc:
                print(f"-> error {exc.__class__.__name__}", flush=True)

            if checkpoint_path and (index % save_every == 0 or index == total):
                checkpoint()
                print(f"[mcpso] partial detail checkpoint saved: {checkpoint_path}")
    except KeyboardInterrupt:
        checkpoint()
        print(f"\n[mcpso] interrupted; partial detail checkpoint saved: {checkpoint_path}")
        raise
    return enriched


def crawl_mcpso(limit, timestamp, output_dir, max_pages=1):
    crawler = McpsoCrawler()
    builder = make_builder()
    records = []
    crawler._start_chromedriver()
    driver = None
    try:
        from selenium import webdriver as selenium_webdriver
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.chrome.service import Service

        options = Options()
        options.add_argument("--headless")
        options.add_argument("--window-size=1920,1080")
        service = Service(executable_path=crawler.chromedriver_path)
        driver = selenium_webdriver.Chrome(service=service, options=options)
        servers = []
        for page in range(1, max_pages + 1):
            servers.extend(crawler.crawl_page(driver, page))
        checkpoint_path = output_dir / "mcpso" / f"mcpso_detail_partial_{timestamp}.json"
        detail_limit = min(len(servers), max(limit * 3, limit))
        if hasattr(crawler, "enrich_details"):
            try:
                crawler.enrich_details(driver, servers, detail_limit=detail_limit)
            finally:
                enriched_so_far = [server for server in servers if server.get("github_url")]
                save_mcpso_detail_checkpoint(
                    checkpoint_path,
                    servers,
                    enriched_so_far,
                    detail_limit,
                    detail_limit,
                )
                print(f"[mcpso] partial detail checkpoint saved: {checkpoint_path}")
            enriched = [server for server in servers if server.get("github_url")][:limit]
        else:
            enriched = enrich_mcpso_details(
                driver,
                servers,
                detail_limit=detail_limit,
                checkpoint_path=checkpoint_path,
            )[:limit]
        records = builder.build_records(enriched, source="mcpso", enrich_with_github=True)
    finally:
        if driver:
            driver.quit()
        crawler._stop_chromedriver()
    path = save_market(builder, records, "mcpso", output_dir, timestamp)
    return path, records


def _latest_smithery_raw_file():
    raw_files = [
        path for path in Path("mcp_servers/smithery").glob("smithery_*.json")
        if re.fullmatch(r"smithery_\d{8}_\d{2}\.json", path.name)
    ]
    return max(raw_files, key=lambda p: p.stat().st_mtime) if raw_files else None


def _fetch_smithery_api_servers(limit):
    api_key = os.getenv("SMITHERY_API_KEY")
    if not api_key:
        return []
    servers = []
    page = 1
    page_size = min(100, max(limit * 3, 20))
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    while len(servers) < limit:
        url = f"https://registry.smithery.ai/servers?page={page}&pageSize={page_size}"
        resp = requests.get(url, headers=headers, timeout=30)
        resp.raise_for_status()
        batch = resp.json().get("servers", [])
        if not batch:
            break
        servers.extend(batch)
        if len(batch) < page_size:
            break
        page += 1
    return servers


def crawl_smithery(limit, timestamp, output_dir, raw_file=None):
    builder = make_builder()
    records = []
    servers = []
    if raw_file:
        raw_path = Path(raw_file)
    else:
        raw_path = _latest_smithery_raw_file()
    if raw_path and raw_path.exists():
        print(f"[smithery] Loading raw candidates from {raw_path}")
        data = json.loads(raw_path.read_text(encoding="utf-8"))
        raw_servers = data.get("servers", [])
    else:
        raw_servers = _fetch_smithery_api_servers(limit=max(limit * 3, limit))

    raw_servers = sorted(raw_servers, key=lambda item: item.get("use_count", 0) or item.get("useCount", 0), reverse=True)
    for server in raw_servers:
        if len(servers) >= limit:
            break
        homepage = str(server.get("homepage", ""))
        github_url = server.get("github_url") or (homepage if "github.com" in homepage else "")
        if not github_url:
            continue
        servers.append(
            {
                "qualified_name": server.get("qualified_name") or server.get("qualifiedName", ""),
                "name": server.get("name") or server.get("displayName") or server.get("qualified_name") or "",
                "description": server.get("description", ""),
                "homepage": homepage,
                "detail_url": server.get("detail_url") or homepage,
                "github_url": github_url,
                "categories": server.get("categories") or server.get("tags", []),
                "use_count": server.get("use_count") or server.get("useCount", 0),
                "source": "smithery",
            }
        )

    if not servers:
        print("[smithery] No GitHub-backed candidates found.")

    records = builder.build_records(servers, source="smithery", enrich_with_github=True)
    path = save_market(builder, records, "smithery", output_dir, timestamp)
    return path, records


def main():
    parser = argparse.ArgumentParser(description="Adjustable compact crawl runner for MCP markets.")
    parser.add_argument("--markets", default="awesome,glama,cursor,mcpmarket,mcpso,smithery")
    parser.add_argument("--limit", type=int, default=5, help="Default records per market.")
    parser.add_argument("--awesome-limit", type=int)
    parser.add_argument("--glama-limit", type=int)
    parser.add_argument("--cursor-limit", type=int)
    parser.add_argument("--mcpmarket-limit", type=int)
    parser.add_argument("--mcpso-limit", type=int)
    parser.add_argument("--smithery-limit", type=int)
    parser.add_argument("--mcpso-pages", type=int, default=1)
    parser.add_argument("--cursor-max-candidates", type=int, default=200)
    parser.add_argument("--mcpmarket-browser", action="store_true", help="Use Selenium as a fallback for MCPMarket candidate discovery.")
    parser.add_argument("--smithery-raw-file")
    parser.add_argument("--output-dir", default="mcp_servers/compact_runs")
    parser.add_argument("--github-concurrency", type=int, default=1, help="Concurrent GitHub enrichment workers per market.")
    parser.add_argument("--github-cache-dir", default="mcp_servers/cache/compact_tool_records")
    parser.add_argument("--no-github-cache", action="store_true")
    parser.add_argument("--refresh-github-cache", action="store_true")
    parser.add_argument("--no-combine", action="store_true")
    parser.add_argument("--no-filter-low-value", action="store_true")
    parser.add_argument("--llm-eval", action="store_true", help="Evaluate the cleaned combined output with an LLM.")
    parser.add_argument("--llm-model", default="deepseek-chat")
    parser.add_argument("--llm-base-url", default="https://api.deepseek.com")
    parser.add_argument("--llm-api-key")
    parser.add_argument("--llm-limit", type=int)
    parser.add_argument("--llm-max-tools", type=int, default=80)
    args = parser.parse_args()

    global BUILDER_OPTIONS
    BUILDER_OPTIONS = {
        "cache_dir": args.github_cache_dir,
        "use_cache": not args.no_github_cache,
        "refresh_cache": args.refresh_github_cache,
        "concurrency": args.github_concurrency,
    }

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = Path(args.output_dir) / timestamp
    output_dir.mkdir(parents=True, exist_ok=True)
    selected = [market.strip() for market in args.markets.split(",") if market.strip()]
    limits = {
        "awesome": args.awesome_limit or args.limit,
        "glama": args.glama_limit or args.limit,
        "cursor": args.cursor_limit or args.limit,
        "mcpmarket": args.mcpmarket_limit or args.limit,
        "mcpso": args.mcpso_limit or args.limit,
        "smithery": args.smithery_limit or args.limit,
    }

    runners = {
        "awesome": lambda: crawl_awesome(limits["awesome"], timestamp, output_dir),
        "glama": lambda: crawl_glama(limits["glama"], timestamp, output_dir),
        "cursor": lambda: crawl_cursor(limits["cursor"], timestamp, output_dir, args.cursor_max_candidates),
        "mcpmarket": lambda: crawl_mcpmarket(limits["mcpmarket"], timestamp, output_dir, use_browser=args.mcpmarket_browser),
        "mcpso": lambda: crawl_mcpso(limits["mcpso"], timestamp, output_dir, args.mcpso_pages),
        "smithery": lambda: crawl_smithery(limits["smithery"], timestamp, output_dir, args.smithery_raw_file),
    }

    market_files = []
    summary = {"started_at": datetime.now().isoformat(), "output_dir": str(output_dir), "markets": {}}
    for market in selected:
        if market not in runners:
            print(f"Skip unknown market: {market}")
            continue
        try:
            path, records = runners[market]()
            market_files.append(path)
            summary["markets"][market] = {**stats(records), "file": str(path)}
        except Exception as exc:
            summary["markets"][market] = {"error": f"{exc.__class__.__name__}: {exc}"}
            print(f"[{market}] ERROR {exc.__class__.__name__}: {exc}")

    if market_files and not args.no_combine:
        combined_raw = output_dir / f"combined_compact_raw_{timestamp}.json"
        combined_cleaned = output_dir / f"combined_compact_cleaned_{timestamp}.json"
        low_value = output_dir / f"combined_compact_low_value_{timestamp}.json"
        combine_market_outputs(market_files, combined_raw)
        process_our_dataset(
            combined_raw,
            combined_cleaned,
            filter_low_value=not args.no_filter_low_value,
            min_tools=1,
            low_value_output=low_value,
        )
        summary["combined"] = {
            "raw": str(combined_raw),
            "cleaned": str(combined_cleaned),
            "low_value": str(low_value),
        }
        if args.llm_eval:
            llm_output = output_dir / f"combined_compact_cleaned_llm_risk_{timestamp}.json"
            risky_descriptions_output = output_dir / f"combined_compact_cleaned_risky_descriptions_{timestamp}.json"
            summary["llm_evaluation"] = {
                "input": str(combined_cleaned),
                "output": str(llm_output),
                "risky_descriptions_output": str(risky_descriptions_output),
                "model": args.llm_model,
                "limit": args.llm_limit,
                "status": "started",
            }
            try:
                evaluate_file(
                    combined_cleaned,
                    llm_output,
                    model=args.llm_model,
                    base_url=args.llm_base_url,
                    api_key=args.llm_api_key,
                    limit=args.llm_limit,
                    max_tools=args.llm_max_tools,
                    risky_descriptions_output=risky_descriptions_output,
                )
                summary["llm_evaluation"]["status"] = "success"
            except Exception as exc:
                summary["llm_evaluation"]["status"] = "failed"
                summary["llm_evaluation"]["error"] = f"{exc.__class__.__name__}: {exc}"
                print(f"[llm] ERROR {exc.__class__.__name__}: {exc}")

    summary["finished_at"] = datetime.now().isoformat()
    summary_path = output_dir / f"run_summary_{timestamp}.json"
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"Summary saved to {summary_path}")


if __name__ == "__main__":
    main()
