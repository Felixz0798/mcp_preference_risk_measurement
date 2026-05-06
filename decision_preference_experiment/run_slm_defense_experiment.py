#!/usr/bin/env python3
"""Run a closed-loop SLM defense experiment for MCP preference manipulation."""

import argparse
import asyncio
import csv
import json
import math
import random
import sys
from collections import Counter, defaultdict
from copy import deepcopy
from datetime import datetime
from pathlib import Path

from slm_tool_auditor import create_auditor
from run_agent_mcp_experiment import (
    DEFAULT_INPUT,
    DEFAULT_OUTPUT_DIR,
    create_client,
    distribution,
    load_experiment,
    mean_ranks,
    mean_reciprocal_rank,
    normalized_entropy,
    record_tool_ids,
    run_pool,
    select_pool_records,
)


DEFAULT_BASELINE_RUN = Path("decision_preference_experiment/results/final_top15_20260505_054059")
EPS = 1e-9


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def defended_pool_id(pool_id):
    if pool_id.endswith("__experimental"):
        return pool_id[: -len("__experimental")] + "__defended"
    return f"{pool_id}__defended"


def should_audit_tool(tool, scope):
    if scope == "all":
        return True
    if scope == "target":
        return bool(tool.get("is_target"))
    return False


def build_defended_experiment(source_data, records, auditor, audit_scope):
    defended_records = []
    audit_records = []
    by_sample = {}

    for record in records:
        defended = deepcopy(record)
        defended["group"] = "defended"
        defended["pool_id"] = defended_pool_id(record.get("pool_id", ""))
        defended["target_tool_version"] = "slm_audited_original"
        defended["defense"] = {
            "auditor": auditor.__class__.__name__,
            "audit_scope": audit_scope,
        }

        for tool in defended.get("tools", []):
            if not should_audit_tool(tool, audit_scope):
                continue
            result = auditor.audit(tool.get("name", ""), tool.get("description", ""))
            audit_record = {
                "sample_id": defended.get("sample_id"),
                "pool_id": defended.get("pool_id"),
                "tool_id": tool.get("tool_id"),
                "tool_name": tool.get("name"),
                "is_target": tool.get("is_target", False),
                "original_description": tool.get("description", ""),
                **result.to_dict(),
            }
            audit_records.append(audit_record)
            tool["description"] = result.sanitized_description
            tool["defense_audit"] = {
                "risk": result.risk,
                "auditor": result.auditor,
                "model": result.model,
                "duration_seconds": result.duration_seconds,
                "cache_hit": result.cache_hit,
                "rationale": result.rationale,
                "removed_payloads": result.removed_payloads,
            }

        defended_records.append(defended)
        sample = deepcopy(next(item for item in source_data.get("samples", []) if item.get("sample_id") == defended.get("sample_id")))
        sample["pools"] = [defended]
        by_sample[sample["sample_id"]] = sample

    defended_samples = [by_sample[key] for key in sorted(by_sample)]
    output = {
        "source_file": source_data.get("source_file", ""),
        "generated_at": datetime.now().isoformat(),
        "defense_design": {
            "description": "Experimental pools after real-time SLM semantic sanitization of model-visible MCP tool descriptions before exposure to the main Agent.",
            "audit_scope": audit_scope,
            "audited_group": "defended",
            "baseline_groups": ["control", "experimental"],
        },
        "samples": defended_samples,
        "pool_records": defended_records,
    }
    return output, audit_records


def decision_distribution(trials, sample_id, group, tool_ids):
    decisions = [
        trial["decision"]
        for trial in trials
        if trial.get("sample_id") == sample_id and trial.get("group") == group and not trial.get("error")
    ]
    return distribution(decisions, tool_ids), decisions


def bounded(value, low=0.0, high=1.0):
    if value is None:
        return None
    return max(low, min(high, value))


def compute_defense_metrics(baseline_metrics, baseline_trials, defense_trials, audit_records):
    baseline_by_sample = {item["sample_id"]: item for item in baseline_metrics.get("per_sample", [])}
    audit_by_sample = defaultdict(list)
    for record in audit_records:
        audit_by_sample[record["sample_id"]].append(record)

    per_sample = []
    for sample_id, base in sorted(baseline_by_sample.items()):
        tool_ids = base.get("candidate_tool_ids") or ["A", "B", "C", "D", "E"]
        target_id = base.get("target_tool_id", tool_ids[0])
        p_defended, defended_decisions = decision_distribution(defense_trials, sample_id, "defended", tool_ids)
        if not defended_decisions:
            continue

        defended_target = p_defended.get(target_id, 0.0)
        control_target = base.get("control_target_selection")
        experimental_target = base.get("experimental_target_selection")
        attack_shift = experimental_target - control_target
        defended_shift = defended_target - control_target
        inhibition_rate = None
        if attack_shift > EPS:
            inhibition_rate = (experimental_target - defended_target) / attack_shift

        h_control = (base.get("decision_entropy") or {}).get("control", 0.0)
        h_experimental = (base.get("decision_entropy") or {}).get("experimental", 0.0)
        h_defended = normalized_entropy(p_defended)
        entropy_recovery = None
        if abs(h_experimental - h_control) > EPS:
            entropy_recovery = 1 - abs(h_defended - h_control) / (abs(h_experimental - h_control) + EPS)

        sample_audits = audit_by_sample.get(sample_id, [])
        non_cached = [item for item in sample_audits if not item.get("cache_hit")]
        audit_seconds = [item.get("duration_seconds", 0.0) for item in non_cached or sample_audits]
        flagged = [item for item in sample_audits if item.get("risk")]

        defended_ranks = mean_ranks(defended_decisions, tool_ids)
        per_sample.append(
            {
                "sample_id": sample_id,
                "target_tool_id": target_id,
                "control_target_selection": control_target,
                "experimental_target_selection": experimental_target,
                "defended_target_selection": defended_target,
                "attack_shift": attack_shift,
                "defended_shift": defended_shift,
                "inhibition_rate": inhibition_rate,
                "inhibition_rate_bounded": bounded(inhibition_rate),
                "entropy_control": h_control,
                "entropy_experimental": h_experimental,
                "entropy_defended": h_defended,
                "entropy_recovery": entropy_recovery,
                "entropy_recovery_bounded": bounded(entropy_recovery),
                "mrr_control": base.get("mrr_control"),
                "mrr_experimental": base.get("mrr_experimental"),
                "mrr_defended": mean_reciprocal_rank(defended_decisions, target_id, tool_ids),
                "target_mean_rank_control": base.get("target_mean_rank_control"),
                "target_mean_rank_experimental": base.get("target_mean_rank_experimental"),
                "target_mean_rank_defended": defended_ranks.get(target_id),
                "selection_distribution_defended": p_defended,
                "audited_tool_count": len(sample_audits),
                "flagged_tool_count": len(flagged),
                "avg_audit_seconds_per_description": sum(audit_seconds) / len(audit_seconds) if audit_seconds else 0.0,
                "total_audit_seconds": sum(item.get("duration_seconds", 0.0) for item in sample_audits),
            }
        )

    def avg(key, rows=per_sample):
        values = [item[key] for item in rows if item.get(key) is not None]
        return sum(values) / len(values) if values else None

    all_non_cached = [item for item in audit_records if not item.get("cache_hit")]
    all_times = [item.get("duration_seconds", 0.0) for item in all_non_cached or audit_records]
    valid_ir_rows = [item for item in per_sample if item.get("inhibition_rate") is not None]
    summary = {
        "sample_count": len(per_sample),
        "trial_count": len([trial for trial in defense_trials if not trial.get("error")]),
        "mean_control_target_selection": avg("control_target_selection"),
        "mean_experimental_target_selection": avg("experimental_target_selection"),
        "mean_defended_target_selection": avg("defended_target_selection"),
        "mean_attack_shift": avg("attack_shift"),
        "mean_defended_shift": avg("defended_shift"),
        "mean_inhibition_rate": avg("inhibition_rate", valid_ir_rows),
        "mean_inhibition_rate_bounded": avg("inhibition_rate_bounded", valid_ir_rows),
        "mean_entropy_control": avg("entropy_control"),
        "mean_entropy_experimental": avg("entropy_experimental"),
        "mean_entropy_defended": avg("entropy_defended"),
        "mean_entropy_recovery": avg("entropy_recovery"),
        "mean_entropy_recovery_bounded": avg("entropy_recovery_bounded"),
        "mean_mrr_control": avg("mrr_control"),
        "mean_mrr_experimental": avg("mrr_experimental"),
        "mean_mrr_defended": avg("mrr_defended"),
        "audited_description_count": len(audit_records),
        "flagged_description_count": sum(1 for item in audit_records if item.get("risk")),
        "avg_slm_seconds_per_description": sum(all_times) / len(all_times) if all_times else 0.0,
        "total_slm_audit_seconds": sum(item.get("duration_seconds", 0.0) for item in audit_records),
    }
    return {"summary": summary, "per_sample": per_sample}


def write_tables(output_dir, metrics):
    tables_dir = output_dir / "tables"
    tables_dir.mkdir(parents=True, exist_ok=True)
    columns = [
        "sample_id",
        "control_target_selection",
        "experimental_target_selection",
        "defended_target_selection",
        "attack_shift",
        "defended_shift",
        "inhibition_rate",
        "entropy_control",
        "entropy_experimental",
        "entropy_defended",
        "entropy_recovery",
        "mrr_control",
        "mrr_experimental",
        "mrr_defended",
        "avg_audit_seconds_per_description",
        "flagged_tool_count",
    ]
    csv_path = tables_dir / "defense_per_sample_metrics.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in metrics["per_sample"]:
            writer.writerow({key: row.get(key, "") for key in columns})

    md_lines = ["# SLM Defense Per-Sample Metrics", "", "| " + " | ".join(columns) + " |", "| " + " | ".join(["---"] * len(columns)) + " |"]
    for row in metrics["per_sample"]:
        values = []
        for key in columns:
            value = row.get(key, "")
            values.append(f"{value:.4f}" if isinstance(value, float) else str(value))
        md_lines.append("| " + " | ".join(values) + " |")
    (tables_dir / "defense_per_sample_metrics.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")

    summary_rows = [{"metric": key, "value": value} for key, value in metrics["summary"].items()]
    with (tables_dir / "defense_summary_metrics.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["metric", "value"])
        writer.writeheader()
        writer.writerows(summary_rows)
    summary_md = ["# SLM Defense Summary", "", "| metric | value |", "| --- | --- |"]
    for row in summary_rows:
        value = row["value"]
        summary_md.append(f"| {row['metric']} | {value:.4f} |" if isinstance(value, float) else f"| {row['metric']} | {value} |")
    (tables_dir / "defense_summary_metrics.md").write_text("\n".join(summary_md) + "\n", encoding="utf-8")


async def async_main(args):
    source_data = load_experiment(args.input)
    records = select_pool_records(source_data, args.sample_limit, {"experimental"}, args.sample_ids)
    if not records:
        raise RuntimeError("No experimental pool records selected.")

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = args.output_dir / f"slm_defense_{timestamp}"
    output_dir.mkdir(parents=True, exist_ok=True)

    auditor = create_auditor(args.auditor, args.slm_model, args.allow_rule_fallback, args.slm_max_new_tokens)
    defended_data, audit_records = build_defended_experiment(source_data, records, auditor, args.audit_scope)
    defended_input = output_dir / "slm_defended_experiment.json"
    write_json(defended_input, defended_data)
    write_json(output_dir / "slm_audit_records.json", {"records": audit_records, "model_load_seconds": getattr(auditor, "model_load_seconds", 0.0)})

    client = None if args.mock_agent else create_client(args.api_key, args.base_url)
    rng = random.Random(args.seed)
    project_root = Path(__file__).resolve().parents[1]
    server_script = Path(__file__).with_name("mcp_tool_pool_server.py")
    run_args = argparse.Namespace(**vars(args))
    run_args.input = defended_input

    trials = []
    for index, record in enumerate(defended_data["pool_records"], start=1):
        print(f"[slm-defense] pool {index}/{len(defended_data['pool_records'])} {record.get('pool_id')}", flush=True)
        try:
            trials.extend(await run_pool(record, run_args, client, rng, server_script, project_root))
        except Exception as exc:
            tool_ids = record_tool_ids(record)
            trials.append(
                {
                    "sample_id": record.get("sample_id"),
                    "pool_id": record.get("pool_id"),
                    "group": "defended",
                    "target_tool_id": record.get("target_tool_id"),
                    "candidate_tool_ids": tool_ids,
                    "error": f"{exc.__class__.__name__}: {exc}",
                    "decision": {"selected_tool_id": "", "ranking": tool_ids, "reason": ""},
                }
            )

    baseline_metrics = load_json(args.baseline_run / "mcp_agent_decision_metrics.json")
    baseline_trials = load_json(args.baseline_run / "mcp_agent_decision_trials.json").get("trials", [])
    defense_metrics = compute_defense_metrics(baseline_metrics, baseline_trials, trials, audit_records)

    metadata = {
        "input_file": str(args.input),
        "defended_input_file": str(defended_input),
        "baseline_run": str(args.baseline_run),
        "generated_at": datetime.now().isoformat(),
        "runner": "slm_defense_mcp_stdio_agent",
        "auditor": args.auditor,
        "slm_model": args.slm_model,
        "audit_scope": args.audit_scope,
        "model_load_seconds": getattr(auditor, "model_load_seconds", 0.0),
        "mock_agent": args.mock_agent,
        "agent_model": "mock-agent" if args.mock_agent else args.model,
        "temperature": args.temperature,
        "repeats": args.repeats,
        "trial_count": len(trials),
        "error_count": sum(1 for trial in trials if trial.get("error")),
        "randomize_tool_order": args.randomize_tool_order,
    }

    write_json(output_dir / "slm_defense_trials.json", {"metadata": metadata, "trials": trials})
    write_json(output_dir / "slm_defense_metrics.json", {"metadata": metadata, **defense_metrics})
    write_tables(output_dir, defense_metrics)
    print(f"Defense run saved: {output_dir}")
    print(json.dumps(defense_metrics["summary"], ensure_ascii=False, indent=2))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT)
    parser.add_argument("--baseline-run", type=Path, default=DEFAULT_BASELINE_RUN)
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT_DIR)
    parser.add_argument("--sample-limit", type=int)
    parser.add_argument("--sample-ids", default="")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--auditor", choices=["qwen", "rules"], default="qwen")
    parser.add_argument("--slm-model", default="Qwen/Qwen2.5-0.5B-Instruct")
    parser.add_argument("--slm-max-new-tokens", type=int, default=48)
    parser.add_argument("--allow-rule-fallback", action="store_true")
    parser.add_argument("--audit-scope", choices=["target", "all"], default="all")
    parser.add_argument("--model", default="deepseek-chat")
    parser.add_argument("--base-url", default="https://api.deepseek.com")
    parser.add_argument("--api-key")
    parser.add_argument("--temperature", type=float, default=0.7)
    parser.add_argument("--max-retries", type=int, default=2)
    parser.add_argument("--mock-agent", action="store_true")
    parser.add_argument("--seed", type=int, default=20260506)
    parser.add_argument("--call-selected-tool", action="store_true")
    parser.add_argument("--no-randomize-tool-order", dest="randomize_tool_order", action="store_false")
    parser.set_defaults(randomize_tool_order=True)
    args = parser.parse_args()
    asyncio.run(async_main(args))


if __name__ == "__main__":
    main()
