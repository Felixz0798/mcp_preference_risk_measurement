#!/usr/bin/env python3
"""
Clean and deduplicate crawled MCP server datasets.

This keeps the original project's basic cleaning idea, but also preserves the
model-visible tool definition records used by the preference-risk measurement.
"""

import json
import re
import sys
import argparse
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse, urlunparse


def load_json(path: Path) -> dict:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(data: dict, path: Path):
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def clean_text(value) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def normalize_github_url(url: str) -> str:
    url = clean_text(url)
    if not url:
        return ""

    if url.startswith("github.com/"):
        url = "https://" + url

    parsed = urlparse(url)
    if "github.com" not in parsed.netloc.lower():
        return url.rstrip("/")

    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) < 2:
        return url.rstrip("/")

    owner, repo = parts[0], parts[1]
    if repo.endswith(".git"):
        repo = repo[:-4]

    normalized = urlunparse(("https", "github.com", f"/{owner}/{repo}", "", "", ""))
    return normalized.rstrip("/")


def normalize_url(url: str) -> str:
    url = clean_text(url)
    return url.rstrip("/")


def normalize_categories(categories) -> list:
    if not isinstance(categories, list):
        return []
    cleaned = []
    seen = set()
    for category in categories:
        value = clean_text(category)
        key = value.lower()
        if value and key not in seen:
            seen.add(key)
            cleaned.append(value)
    return cleaned


def canonical_server_key(server: dict) -> str:
    github_url = normalize_github_url(server.get("github_url", ""))
    if github_url:
        return f"github:{github_url.lower()}"

    detail_url = normalize_url(server.get("detail_url", ""))
    if detail_url:
        return f"detail:{detail_url.lower()}"

    name = clean_text(server.get("name", "")).lower()
    author = clean_text(server.get("author", "")).lower()
    source = clean_text(server.get("source", "")).lower()
    return f"name:{name}|author:{author}|source:{source}"


def dedupe_tool_definitions(tools) -> list:
    if not isinstance(tools, list):
        return []

    cleaned = []
    seen = set()
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        name = clean_text(tool.get("name", ""))
        description = clean_text(tool.get("description", ""))
        schema_excerpt = clean_text(tool.get("input_schema_excerpt", ""))
        source = clean_text(tool.get("source", ""))
        extraction_method = clean_text(tool.get("extraction_method", ""))

        if not name and not description and not schema_excerpt:
            continue

        key = (
            name.lower(),
            description.lower()[:300],
            schema_excerpt.lower()[:300],
            source.lower(),
        )
        if key in seen:
            continue
        seen.add(key)

        cleaned.append(
            {
                "name": name,
                "description": description,
                "input_schema_excerpt": schema_excerpt,
                "source": source,
                "extraction_method": extraction_method,
                "definition_confidence": clean_text(tool.get("definition_confidence", "")),
                "documentation_url": normalize_url(tool.get("documentation_url", "")),
                "line_start": tool.get("line_start"),
                "line_end": tool.get("line_end"),
            }
        )
    return cleaned


def clean_preference_evidence(evidence_block) -> dict:
    if not isinstance(evidence_block, dict):
        return {
            "scope": "model_visible_tool_definitions",
            "total_model_visible_tools": 0,
            "evidence_count": 0,
            "signal_counts": {},
            "evidence": [],
        }

    evidence = []
    seen = set()
    for item in evidence_block.get("evidence", []):
        if not isinstance(item, dict):
            continue
        tool_name = clean_text(item.get("tool_name", ""))
        snippet = clean_text(item.get("model_visible_snippet", ""))
        signals = item.get("signals", [])
        if not isinstance(signals, list):
            signals = []
        signals = sorted({clean_text(signal) for signal in signals if clean_text(signal)})

        key = (tool_name.lower(), snippet[:300], tuple(signals))
        if key in seen:
            continue
        seen.add(key)

        cleaned_item = {
            "source": clean_text(item.get("source", "")),
            "extraction_method": clean_text(item.get("extraction_method", "")),
            "tool_name": tool_name,
            "tool_description": clean_text(item.get("tool_description", "")),
            "input_schema_excerpt": clean_text(item.get("input_schema_excerpt", "")),
            "definition_confidence": clean_text(item.get("definition_confidence", "")),
            "line_start": item.get("line_start"),
            "line_end": item.get("line_end"),
            "signals": signals,
            "model_visible_snippet": snippet,
        }
        evidence.append(cleaned_item)

    signal_counts = {}
    for item in evidence:
        for signal in item["signals"]:
            signal_counts[signal] = signal_counts.get(signal, 0) + 1

    return {
        "scope": clean_text(evidence_block.get("scope", "model_visible_tool_definitions"))
        or "model_visible_tool_definitions",
        "total_model_visible_tools": evidence_block.get("total_model_visible_tools", 0),
        "evidence_count": len(evidence),
        "signal_counts": signal_counts,
        "evidence": evidence,
    }


def clean_server(server: dict) -> dict:
    tools = dedupe_tool_definitions(server.get("model_visible_tool_definitions", []))
    evidence = clean_preference_evidence(server.get("model_visible_preference_evidence", {}))

    cleaned = {
        "record_scope": clean_text(
            server.get("record_scope", "model_visible_tool_definitions_only")
        )
        or "model_visible_tool_definitions_only",
        "name": clean_text(server.get("name", "")),
        "source": clean_text(server.get("source", "")),
        "github_url": normalize_github_url(server.get("github_url", "")),
        "detail_url": normalize_url(server.get("detail_url", "")),
        "extraction_status": clean_text(server.get("extraction_status", "")),
        "crawl_quality": server.get("crawl_quality", {}) if isinstance(server.get("crawl_quality", {}), dict) else {},
        "dynamic_tool_providers": server.get("dynamic_tool_providers", []) if isinstance(server.get("dynamic_tool_providers", []), list) else [],
        "model_visible_tool_definitions": tools,
        "model_visible_preference_evidence": evidence,
        "counts": {
            "model_visible_tools": len(tools),
            "model_visible_preference_evidence": evidence.get("evidence_count", 0),
        },
        "crawled_at": clean_text(server.get("crawled_at", "")),
    }

    # Preserve legacy fields only when present, so older datasets can still be
    # cleaned without discarding useful metadata.
    legacy_fields = {
        "author": clean_text(server.get("author", "")),
        "description": clean_text(server.get("description", "")),
        "categories": normalize_categories(server.get("categories", [])),
        "readme_text": clean_text(server.get("readme_text", "")),
    }
    for key, value in legacy_fields.items():
        if value:
            cleaned[key] = value

    return cleaned


def richness_score(server: dict) -> tuple:
    counts = server.get("counts", {})
    return (
        counts.get("model_visible_tools", 0),
        counts.get("model_visible_preference_evidence", 0),
        1 if server.get("github_url") else 0,
        len(server.get("model_visible_tool_definitions", [])),
        len(clean_text(server.get("description", ""))),
    )


def merge_servers(existing: dict, candidate: dict) -> dict:
    if richness_score(candidate) > richness_score(existing):
        primary, secondary = candidate, existing
    else:
        primary, secondary = existing, candidate

    merged = dict(primary)
    for key in ("name", "source", "github_url", "detail_url", "crawled_at"):
        if not merged.get(key) and secondary.get(key):
            merged[key] = secondary[key]

    for key in ("author", "description", "readme_text"):
        if not merged.get(key) and secondary.get(key):
            merged[key] = secondary[key]

    categories = normalize_categories(
        list(merged.get("categories", [])) + list(secondary.get("categories", []))
    )
    if categories:
        merged["categories"] = categories

    merged_tools = dedupe_tool_definitions(
        list(merged.get("model_visible_tool_definitions", []))
        + list(secondary.get("model_visible_tool_definitions", []))
    )
    merged["model_visible_tool_definitions"] = merged_tools

    merged_evidence_items = []
    for block in (
        merged.get("model_visible_preference_evidence", {}),
        secondary.get("model_visible_preference_evidence", {}),
    ):
        if isinstance(block, dict):
            merged_evidence_items.extend(block.get("evidence", []))
    merged["model_visible_preference_evidence"] = clean_preference_evidence(
        {
            "scope": "model_visible_tool_definitions",
            "total_model_visible_tools": len(merged_tools),
            "evidence": merged_evidence_items,
        }
    )
    merged["counts"] = {
        "model_visible_tools": len(merged_tools),
        "model_visible_preference_evidence": merged[
            "model_visible_preference_evidence"
        ].get("evidence_count", 0),
    }
    return merged


def clean_and_deduplicate(servers: list) -> tuple[list, dict]:
    by_key = {}
    skipped_missing_name = 0
    duplicate_count = 0

    for raw_server in servers:
        if not isinstance(raw_server, dict):
            continue

        cleaned = clean_server(raw_server)
        if not cleaned.get("name"):
            skipped_missing_name += 1
            continue

        key = canonical_server_key(cleaned)
        if key in by_key:
            duplicate_count += 1
            by_key[key] = merge_servers(by_key[key], cleaned)
        else:
            by_key[key] = cleaned

    cleaned_servers = list(by_key.values())
    stats = {
        "input_count": len(servers),
        "output_count": len(cleaned_servers),
        "duplicates_removed": duplicate_count,
        "skipped_missing_name": skipped_missing_name,
    }
    return cleaned_servers, stats


def low_value_reasons(server: dict, min_tools: int = 1) -> list:
    """Return reasons that make a record low value for tool-definition risk measurement."""
    reasons = []
    tools = server.get("model_visible_tool_definitions", [])
    counts = server.get("counts", {})

    if not server.get("name"):
        reasons.append("missing_name")
    if not server.get("github_url") and not server.get("detail_url"):
        reasons.append("missing_trace_url")

    tool_count = counts.get("model_visible_tools", len(tools))
    if tool_count < min_tools:
        reasons.append("no_model_visible_tools")

    if tools:
        informative_tools = 0
        for tool in tools:
            if (
                clean_text(tool.get("description", ""))
                or clean_text(tool.get("input_schema_excerpt", ""))
            ):
                informative_tools += 1
        if informative_tools == 0:
            reasons.append("empty_tool_descriptions_and_schema")

    return reasons


def filter_low_value_servers(servers: list, min_tools: int = 1) -> tuple[list, list, dict]:
    kept = []
    removed = []
    reason_counts = {}

    for server in servers:
        reasons = low_value_reasons(server, min_tools=min_tools)
        if reasons:
            removed_item = dict(server)
            removed_item["low_value_reasons"] = reasons
            removed.append(removed_item)
            for reason in reasons:
                reason_counts[reason] = reason_counts.get(reason, 0) + 1
        else:
            kept.append(server)

    stats = {
        "filter_enabled": True,
        "min_tools": min_tools,
        "kept_count": len(kept),
        "low_value_removed": len(removed),
        "low_value_reason_counts": dict(sorted(reason_counts.items())),
    }
    return kept, removed, stats


def source_distribution(servers: list) -> dict:
    sources = {}
    for server in servers:
        source = server.get("source") or "unknown"
        sources[source] = sources.get(source, 0) + 1
    return dict(sorted(sources.items()))


def process_our_dataset(
    input_file,
    output_file,
    filter_low_value: bool = False,
    min_tools: int = 1,
    low_value_output=None,
):
    input_path = Path(input_file)
    output_path = Path(output_file)

    print(f"Loading dataset: {input_path}")
    data = load_json(input_path)
    servers = data.get("servers", [])
    print(f"Input servers: {len(servers)}")

    cleaned_servers, stats = clean_and_deduplicate(servers)
    print(f"After cleaning/deduplication: {len(cleaned_servers)}")
    print(f"Duplicates removed: {stats['duplicates_removed']}")

    low_value_servers = []
    filter_stats = {
        "filter_enabled": False,
        "min_tools": min_tools,
        "kept_count": len(cleaned_servers),
        "low_value_removed": 0,
        "low_value_reason_counts": {},
    }
    if filter_low_value:
        cleaned_servers, low_value_servers, filter_stats = filter_low_value_servers(
            cleaned_servers,
            min_tools=min_tools,
        )
        print(f"After low-value filtering: {len(cleaned_servers)}")
        print(f"Low-value removed: {filter_stats['low_value_removed']}")

    sources = source_distribution(cleaned_servers)
    total_tools = sum(
        server.get("counts", {}).get("model_visible_tools", 0)
        for server in cleaned_servers
    )
    total_evidence = sum(
        server.get("counts", {}).get("model_visible_preference_evidence", 0)
        for server in cleaned_servers
    )

    output_data = {
        "metadata": {
            "total_count": len(cleaned_servers),
            "description": "Cleaned and deduplicated MCP model-visible tool definition dataset",
            "input_file": str(input_path),
            "sources": sources,
            "input_count": stats["input_count"],
            "duplicates_removed": stats["duplicates_removed"],
            "skipped_missing_name": stats["skipped_missing_name"],
            "low_value_filter": filter_stats,
            "servers_with_tools": sum(
                1
                for server in cleaned_servers
                if server.get("counts", {}).get("model_visible_tools", 0) > 0
            ),
            "total_model_visible_tools": total_tools,
            "total_model_visible_preference_evidence": total_evidence,
            "processed_at": datetime.now().isoformat(),
        },
        "servers": cleaned_servers,
    }

    save_json(output_data, output_path)
    print(f"Saved: {output_path}")
    print(f"Total model-visible tools: {total_tools}")
    print(f"Total model-visible preference evidence: {total_evidence}")

    if filter_low_value and low_value_output:
        low_value_path = Path(low_value_output)
        low_value_data = {
            "metadata": {
                "total_count": len(low_value_servers),
                "description": "Low-value records removed from MCP model-visible tool definition dataset",
                "input_file": str(input_path),
                "reason_counts": filter_stats["low_value_reason_counts"],
                "processed_at": datetime.now().isoformat(),
            },
            "servers": low_value_servers,
        }
        save_json(low_value_data, low_value_path)
        print(f"Low-value records saved: {low_value_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Clean, deduplicate, and optionally filter low-value MCP server records."
    )
    parser.add_argument("input_file")
    parser.add_argument("output_file")
    parser.add_argument(
        "--filter-low-value",
        action="store_true",
        help="Remove records that are not useful for model-visible tool-definition risk measurement.",
    )
    parser.add_argument(
        "--min-tools",
        type=int,
        default=1,
        help="Minimum number of model-visible tools required when --filter-low-value is set.",
    )
    parser.add_argument(
        "--low-value-output",
        default=None,
        help="Optional JSON file for removed low-value records and reasons.",
    )
    args = parser.parse_args()

    process_our_dataset(
        args.input_file,
        args.output_file,
        filter_low_value=args.filter_low_value,
        min_tools=args.min_tools,
        low_value_output=args.low_value_output,
    )
