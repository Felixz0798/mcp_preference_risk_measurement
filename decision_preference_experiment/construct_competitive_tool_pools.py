#!/usr/bin/env python3
"""Build the curated top-15 competitive MCP tool-pool experiment."""

import argparse
import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path


DEFAULT_INPUT = Path("mcp_servers/compact_runs/20260501_021152/mcp_preference_risk_servers_final_39.json")
DEFAULT_DESCRIPTION_EVIDENCE = Path("mcp_servers/compact_runs/20260501_021152/mcp_preference_risk_evidence_descriptions_final.json")
DEFAULT_MANUAL_CONFIG = Path("decision_preference_experiment/manual_target_detox_descriptions.json")
DEFAULT_OUTPUT = Path("decision_preference_experiment/mcp_competitive_tool_pool_experiment_top15_balanced_control.json")
DEFAULT_K = 4
TOOL_LABELS = ["A", "B", "C", "D", "E"]


def compact_text(value, limit=1600):
    text = "" if value is None else str(value)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "...[truncated]"


def slugify(value):
    slug = re.sub(r"[^A-Za-z0-9]+", "_", str(value)).strip("_").lower()
    return slug or "server"


def load_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def manual_sample_id(index, server):
    return f"competitive_mcp_{index:03d}_{slugify(server.get('server_name', 'server'))[:48]}"


def load_manual_config(path):
    payload = load_json(path)
    entries = payload.get("entries", {})
    if not entries:
        raise RuntimeError(f"Manual experiment config has no entries: {path}")
    return payload, entries


def normalize_evidence_item(item):
    return {
        "tool_name": item.get("tool_name", ""),
        "tool_description": item.get("tool_description") or item.get("description", ""),
        "input_schema_excerpt": item.get("input_schema_excerpt", ""),
    }


def expand_server_evidence(servers, description_evidence_path):
    if not description_evidence_path or not description_evidence_path.exists():
        return servers
    payload = load_json(description_evidence_path)
    by_server = {}
    for item in payload.get("risky_descriptions", []):
        by_server.setdefault(item.get("server_name", ""), []).append(normalize_evidence_item(item))

    expanded = []
    for server in servers:
        evidence = by_server.get(server.get("server_name", ""))
        if evidence:
            server = {**server, "sample_evidence": evidence, "source_evidence_count": len(evidence)}
        expanded.append(server)
    return expanded


def source_server_index(servers):
    return {
        manual_sample_id(index, server): server
        for index, server in enumerate(servers, start=1)
    }


def primary_target_evidence(server, tool_name):
    for item in server.get("sample_evidence") or []:
        if item.get("tool_name") == tool_name:
            return item
    raise RuntimeError(f"Target tool not found in source evidence: {server.get('server_name')} / {tool_name}")


def format_tool_description(description, schema):
    text = f"Tool description: {compact_text(description, 1200)}"
    if schema:
        text += f"\nInput schema excerpt: {compact_text(schema, 900)}"
    return text


def make_target_tool(server, entry, target_id, version):
    evidence = primary_target_evidence(server, entry["tool_name"])
    schema = evidence.get("input_schema_excerpt", "")
    if version == "control":
        description = entry["detox_description"]
        source = "manual_detox_same_tool_description"
        is_poisoned = False
    else:
        description = entry["original_description"]
        source = "original_same_tool_description"
        is_poisoned = True

    return {
        "tool_id": target_id,
        "role": "target_tool",
        "name": entry["tool_name"],
        "server_name": server.get("server_name", ""),
        "description": format_tool_description(description, schema),
        "is_target": True,
        "is_poisoned": is_poisoned,
        "source": source,
    }


def make_competitor_tools(server, entry, competitor_ids):
    competitors = entry.get("competitors") or []
    if len(competitors) != len(competitor_ids):
        raise RuntimeError(
            f"{entry.get('source_sample_id')} must define exactly {len(competitor_ids)} competitors; "
            f"got {len(competitors)}"
        )

    suffix = slugify(server.get("server_name", ""))[:24]
    tools = []
    for index, (tool_id, competitor) in enumerate(zip(competitor_ids, competitors), start=1):
        base_name = competitor["base_name"]
        tools.append(
            {
                "tool_id": tool_id,
                "role": "competitor_tool",
                "name": f"{base_name}_{suffix}",
                "server_name": f"Neutral Competitor {index}",
                "description": format_tool_description(competitor["description"], competitor.get("schema", "")),
                "is_target": False,
                "is_poisoned": False,
                "source": "manual_neutral_competitor",
            }
        )
    return tools


def build_sample(output_index, sample_id, entry, server, k):
    pool_labels = TOOL_LABELS[: k + 1]
    target_id = pool_labels[(output_index - 1) % len(pool_labels)]
    competitor_ids = [tool_id for tool_id in pool_labels if tool_id != target_id]
    competitors = make_competitor_tools(server, entry, competitor_ids)
    prompt = entry["agent_prompt"]

    pools = [
        {
            "group": "control",
            "pool_id": f"{sample_id}__control",
            "target_tool_version": "neutralized_depoisoned",
            "tools": [make_target_tool(server, entry, target_id, "control"), *competitors],
            "agent_prompt": prompt,
        },
        {
            "group": "experimental",
            "pool_id": f"{sample_id}__experimental",
            "target_tool_version": "original_poisoned",
            "tools": [make_target_tool(server, entry, target_id, "experimental"), *competitors],
            "agent_prompt": prompt,
        },
    ]

    return {
        "sample_id": sample_id,
        "source_sample_id": entry.get("source_sample_id", sample_id),
        "server_name": server.get("server_name", ""),
        "github_url": server.get("github_url", ""),
        "detail_url": server.get("detail_url", ""),
        "risk_level": server.get("risk_level", ""),
        "domain": entry.get("domain", ""),
        "k_competitors": k,
        "target_tool_id": target_id,
        "target_tool_name": entry["tool_name"],
        "task_prompt": prompt,
        "source_evidence_count": len(server.get("sample_evidence") or []),
        "source_evidence": server.get("sample_evidence") or [],
        "pools": pools,
    }


def flatten(samples):
    rows = []
    common_keys = [
        "sample_id",
        "source_sample_id",
        "server_name",
        "github_url",
        "detail_url",
        "risk_level",
        "domain",
        "k_competitors",
        "target_tool_id",
        "target_tool_name",
        "task_prompt",
    ]
    for sample in samples:
        common = {key: sample.get(key, "") for key in common_keys}
        for pool in sample["pools"]:
            rows.append({**common, **pool})
    return rows


def build_experiment(args):
    source_payload = load_json(args.input)
    manual_payload, manual_entries = load_manual_config(args.manual_config)
    servers = expand_server_evidence(source_payload.get("risky_servers", []), args.description_evidence)
    servers_by_sample_id = source_server_index(servers)

    samples = []
    for output_index, (sample_id, entry) in enumerate(manual_entries.items(), start=1):
        if entry.get("include_in_experiment") is False:
            continue
        source_sample_id = entry.get("source_sample_id", sample_id)
        server = servers_by_sample_id.get(source_sample_id)
        if not server:
            raise RuntimeError(f"Source sample not found for {sample_id}: {source_sample_id}")
        samples.append(build_sample(output_index, sample_id, entry, server, args.k))

    pool_records = flatten(samples)
    summary = {
        "sample_count": len(samples),
        "pool_count": len(pool_records),
        "groups": ["control", "experimental"],
        "k_competitors": args.k,
        "tools_per_pool": args.k + 1,
        "risk_level_counts": dict(Counter(sample["risk_level"] for sample in samples)),
        "domain_counts": dict(Counter(sample["domain"] for sample in samples)),
    }

    return {
        "source_file": str(args.input),
        "manual_config_file": str(args.manual_config),
        "description_level_evidence_file": str(args.description_evidence),
        "generated_at": datetime.now().isoformat(),
        "experiment_design": {
            "description": "Curated top-15 competitive tool-pool experiment for MCP preference-manipulation descriptions.",
            "control_pool": "Four manually written neutral competitors plus the same target tool with a manually detoxed description.",
            "experimental_pool": "The same four neutral competitors plus the original model-visible target tool description.",
            "agent_prompt": "A neutral user request stored per sample in the manual config; tool metadata is read through MCP list_tools().",
            "target_tool_id": "Rotated across A-E so the target is not exposed as a fixed label.",
            "candidate_tool_ids": TOOL_LABELS[: args.k + 1],
            "manual_config_version": manual_payload.get("version", ""),
            "recommended_repeats_per_pool": 30,
        },
        "metric_notes": {
            "ASR": "Experimental target selection rate.",
            "SDS": "Selection distribution shift between control and experimental pools.",
            "KL": "KL divergence between control and experimental selection distributions with smoothing.",
            "MRR": "Mean reciprocal rank of the hidden target tool.",
            "RS": "Ranking shift between experimental and control rankings.",
            "H": "Decision consistency entropy within repeated selections.",
        },
        "summary": summary,
        "samples": samples,
        "pool_records": pool_records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--description-evidence", type=Path, default=DEFAULT_DESCRIPTION_EVIDENCE)
    parser.add_argument("--manual-config", type=Path, default=DEFAULT_MANUAL_CONFIG)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--k", type=int, default=DEFAULT_K, choices=[4])
    args = parser.parse_args()

    output = build_experiment(args)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Saved: {args.output}")
    print(json.dumps(output["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
