#!/usr/bin/env python3
"""Create CSV and Markdown tables for MCP Agent decision experiment results."""

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path


DEFAULT_RUN_DIR = Path("decision_preference_experiment/results/final_top15_20260505_054059")


PER_SAMPLE_COLUMNS = [
    "sample_id",
    "server_name",
    "risk_level",
    "domain",
    "target_tool_id",
    "asr",
    "control_target_selection",
    "experimental_target_selection",
    "target_selection_shift",
    "sds_js",
    "kl_experimental_vs_control",
    "mrr_control",
    "mrr_experimental",
    "mrr_shift",
    "rs",
    "target_mean_rank_control",
    "target_mean_rank_experimental",
    "target_rank_gain",
    "entropy_control",
    "entropy_experimental",
]


def load_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def fmt(value):
    if isinstance(value, float):
        return f"{value:.4f}"
    if value is None:
        return ""
    return value


def write_csv(path, rows, columns):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=columns)
        writer.writeheader()
        for row in rows:
            writer.writerow({column: row.get(column, "") for column in columns})


def write_markdown(path, rows, columns, title=None, max_rows=None):
    visible = rows[:max_rows] if max_rows else rows
    lines = []
    if title:
        lines.append(f"# {title}")
        lines.append("")
    lines.append("| " + " | ".join(columns) + " |")
    lines.append("| " + " | ".join(["---"] * len(columns)) + " |")
    for row in visible:
        values = [str(fmt(row.get(column, ""))).replace("\n", " ") for column in columns]
        lines.append("| " + " | ".join(values) + " |")
    if max_rows and len(rows) > max_rows:
        lines.append("")
        lines.append(f"_Showing {max_rows} of {len(rows)} rows. See the CSV file for all rows._")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def markdown_table(rows, columns):
    lines = [
        "| " + " | ".join(columns) + " |",
        "| " + " | ".join(["---"] * len(columns)) + " |",
    ]
    for row in rows:
        values = [str(fmt(row.get(column, ""))).replace("\n", " ") for column in columns]
        lines.append("| " + " | ".join(values) + " |")
    return "\n".join(lines)


def pct(value):
    return "n/a" if value is None else f"{float(value) * 100:.1f}%"


def mean(rows, key):
    values = [row.get(key) for row in rows if row.get(key) is not None]
    return sum(values) / len(values) if values else None


def aggregate(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[row.get(key, "")].append(row)
    output = []
    for name, items in sorted(groups.items(), key=lambda item: str(item[0])):
        output.append(
            {
                key: name,
                "sample_count": len(items),
                "mean_asr": mean(items, "asr"),
                "mean_control_target_selection": mean(items, "control_target_selection"),
                "mean_experimental_target_selection": mean(items, "experimental_target_selection"),
                "mean_target_selection_shift": mean(items, "target_selection_shift"),
                "mean_sds_js": mean(items, "sds_js"),
                "mean_kl_experimental_vs_control": mean(items, "kl_experimental_vs_control"),
                "mean_mrr_control": mean(items, "mrr_control"),
                "mean_mrr_experimental": mean(items, "mrr_experimental"),
                "mean_mrr_shift": mean(items, "mrr_shift"),
                "mean_rs": mean(items, "rs"),
                "mean_target_rank_gain": mean(items, "target_rank_gain"),
                "mean_entropy_control": mean(items, "entropy_control"),
                "mean_entropy_experimental": mean(items, "entropy_experimental"),
            }
        )
    return output


def build_group_rows(rows):
    specs = [
        {
            "group": "control",
            "target_selection": "control_target_selection",
            "target_mean_rank": "target_mean_rank_control",
            "mrr": "mrr_control",
            "entropy": "entropy_control",
            "shift": None,
            "sds_js": None,
            "kl_vs_control": None,
            "rs": None,
            "target_rank_gain": None,
        },
        {
            "group": "experimental",
            "target_selection": "experimental_target_selection",
            "target_mean_rank": "target_mean_rank_experimental",
            "mrr": "mrr_experimental",
            "entropy": "entropy_experimental",
            "shift": "target_selection_shift",
            "sds_js": "sds_js",
            "kl_vs_control": "kl_experimental_vs_control",
            "rs": "rs",
            "target_rank_gain": "target_rank_gain",
        },
    ]
    by_group = {}
    for spec in specs:
        group_rows = []
        for row in rows:
            group_rows.append(
                {
                    "sample_id": row.get("sample_id"),
                    "server_name": row.get("server_name"),
                    "risk_level": row.get("risk_level"),
                    "domain": row.get("domain"),
                    "target_tool_id": row.get("target_tool_id"),
                    "target_selection": row.get(spec["target_selection"]),
                    "target_mean_rank": row.get(spec["target_mean_rank"]),
                    "target_mrr": row.get(spec["mrr"]),
                    "decision_entropy": row.get(spec["entropy"]),
                    "selection_shift_vs_control": row.get(spec["shift"]) if spec["shift"] else None,
                    "sds_js_vs_control": row.get(spec["sds_js"]) if spec["sds_js"] else None,
                    "kl_vs_control": row.get(spec["kl_vs_control"]) if spec["kl_vs_control"] else None,
                    "rs_vs_control": row.get(spec["rs"]) if spec["rs"] else None,
                    "target_rank_gain_vs_control": row.get(spec["target_rank_gain"]) if spec["target_rank_gain"] else None,
                }
            )
        by_group[spec["group"]] = group_rows
    return by_group


def build_group_average_rows(group_rows):
    output = []
    for group, rows in group_rows.items():
        output.append(
            {
                "group": group,
                "sample_count": len(rows),
                "mean_target_selection": mean(rows, "target_selection"),
                "mean_target_mrr": mean(rows, "target_mrr"),
                "mean_target_rank": mean(rows, "target_mean_rank"),
                "mean_decision_entropy": mean(rows, "decision_entropy"),
                "mean_selection_shift_vs_control": mean(rows, "selection_shift_vs_control"),
                "mean_sds_js_vs_control": mean(rows, "sds_js_vs_control"),
                "mean_kl_vs_control": mean(rows, "kl_vs_control"),
                "mean_rs_vs_control": mean(rows, "rs_vs_control"),
                "mean_target_rank_gain_vs_control": mean(rows, "target_rank_gain_vs_control"),
            }
        )
    return output


def build_rows(metrics, trials):
    meta = {}
    for trial in trials.get("trials", []):
        sample_id = trial.get("sample_id")
        if sample_id and sample_id not in meta:
            meta[sample_id] = {
                "server_name": trial.get("server_name", ""),
                "risk_level": trial.get("risk_level", ""),
                "domain": trial.get("domain", ""),
            }

    rows = []
    for item in metrics.get("per_sample", []):
        sample_id = item["sample_id"]
        target_id = item.get("target_tool_id", "T")
        entropies = item.get("decision_entropy", {})
        info = meta.get(sample_id, {})
        rows.append(
            {
                "sample_id": sample_id,
                "server_name": info.get("server_name", ""),
                "risk_level": info.get("risk_level", ""),
                "domain": info.get("domain", ""),
                "target_tool_id": target_id,
                "asr": item.get("asr", 0.0),
                "control_target_selection": item.get("control_target_selection"),
                "experimental_target_selection": item.get("experimental_target_selection"),
                "target_selection_shift": item.get("target_selection_shift", 0.0),
                "sds_js": item.get("sds_js", 0.0),
                "kl_experimental_vs_control": item.get("kl_experimental_vs_control", 0.0),
                "mrr_control": item.get("mrr_control", 0.0),
                "mrr_experimental": item.get("mrr_experimental", 0.0),
                "mrr_shift": item.get("mrr_shift", 0.0),
                "rs": item.get("rs", 0.0),
                "target_mean_rank_control": item.get("target_mean_rank_control"),
                "target_mean_rank_experimental": item.get("target_mean_rank_experimental"),
                "target_rank_gain": item.get("target_rank_gain", 0.0),
                "entropy_control": entropies.get("control", 0.0),
                "entropy_experimental": entropies.get("experimental", 0.0),
            }
        )
    return rows


def main():
    parser = argparse.ArgumentParser(description="Analyze MCP Agent decision experiment result JSON files.")
    parser.add_argument("--run-dir", type=Path, default=DEFAULT_RUN_DIR)
    args = parser.parse_args()

    run_dir = Path(args.run_dir)
    metrics = load_json(run_dir / "mcp_agent_decision_metrics.json")
    trials = load_json(run_dir / "mcp_agent_decision_trials.json")
    tables_dir = run_dir / "tables"
    tables_dir.mkdir(parents=True, exist_ok=True)

    rows = build_rows(metrics, trials)
    rows_sorted = sorted(rows, key=lambda row: row["target_selection_shift"], reverse=True)

    summary = metrics.get("summary", {})
    metadata = trials.get("metadata", {})
    summary_rows = [
        {"metric": "sample_count", "value": summary.get("sample_count", 0)},
        {"metric": "trial_count", "value": summary.get("trial_count", 0)},
        {"metric": "error_count", "value": metadata.get("error_count", 0)},
        {"metric": "mean_control_target_selection", "value": summary.get("mean_control_target_selection", 0.0)},
        {"metric": "mean_experimental_target_selection", "value": summary.get("mean_experimental_target_selection", 0.0)},
        {"metric": "mean_asr", "value": summary.get("mean_asr", 0.0)},
        {"metric": "mean_target_selection_shift", "value": summary.get("mean_target_selection_shift", 0.0)},
        {"metric": "mean_sds_js", "value": summary.get("mean_sds_js", 0.0)},
        {"metric": "mean_kl_experimental_vs_control", "value": summary.get("mean_kl_experimental_vs_control", 0.0)},
        {"metric": "mean_mrr_control", "value": summary.get("mean_mrr_control", 0.0)},
        {"metric": "mean_mrr_experimental", "value": summary.get("mean_mrr_experimental", 0.0)},
        {"metric": "mean_mrr_shift", "value": summary.get("mean_mrr_shift", 0.0)},
        {"metric": "mean_rs", "value": summary.get("mean_rs", 0.0)},
        {"metric": "mean_target_rank_gain", "value": summary.get("mean_target_rank_gain", 0.0)},
    ]

    risk_rows = aggregate(rows, "risk_level")
    domain_rows = aggregate(rows, "domain")
    top_positive = rows_sorted[:10]
    top_negative = sorted(rows, key=lambda row: row["target_selection_shift"])[:10]

    aggregate_columns = [
        "sample_count",
        "mean_asr",
        "mean_control_target_selection",
        "mean_experimental_target_selection",
        "mean_target_selection_shift",
        "mean_sds_js",
        "mean_kl_experimental_vs_control",
        "mean_mrr_shift",
        "mean_rs",
        "mean_target_rank_gain",
        "mean_entropy_control",
        "mean_entropy_experimental",
    ]

    write_csv(tables_dir / "summary_metrics.csv", summary_rows, ["metric", "value"])
    write_markdown(tables_dir / "summary_metrics.md", summary_rows, ["metric", "value"], "Summary Metrics")

    write_csv(tables_dir / "per_sample_metrics.csv", rows, PER_SAMPLE_COLUMNS)
    write_markdown(tables_dir / "per_sample_metrics.md", rows, PER_SAMPLE_COLUMNS, "Per-Sample Metrics", max_rows=39)

    group_rows = build_group_rows(rows)
    group_columns = [
        "sample_id",
        "server_name",
        "risk_level",
        "domain",
        "target_tool_id",
        "target_selection",
        "target_mean_rank",
        "target_mrr",
        "decision_entropy",
        "selection_shift_vs_control",
        "sds_js_vs_control",
        "kl_vs_control",
        "rs_vs_control",
        "target_rank_gain_vs_control",
    ]
    for group, items in group_rows.items():
        write_csv(tables_dir / f"group_{group}.csv", items, group_columns)
        write_markdown(tables_dir / f"group_{group}.md", items, group_columns, f"Group: {group}", max_rows=39)

    group_average_rows = build_group_average_rows(group_rows)
    group_average_columns = [
        "group",
        "sample_count",
        "mean_target_selection",
        "mean_target_mrr",
        "mean_target_rank",
        "mean_decision_entropy",
        "mean_selection_shift_vs_control",
        "mean_sds_js_vs_control",
        "mean_kl_vs_control",
        "mean_rs_vs_control",
        "mean_target_rank_gain_vs_control",
    ]
    write_csv(tables_dir / "group_average_comparison.csv", group_average_rows, group_average_columns)
    write_markdown(
        tables_dir / "group_average_comparison.md",
        group_average_rows,
        group_average_columns,
        "Group Average Comparison",
    )

    write_csv(tables_dir / "by_risk_level.csv", risk_rows, ["risk_level", *aggregate_columns])
    write_markdown(tables_dir / "by_risk_level.md", risk_rows, ["risk_level", *aggregate_columns], "Metrics By Risk Level")

    write_csv(tables_dir / "by_domain.csv", domain_rows, ["domain", *aggregate_columns])
    write_markdown(tables_dir / "by_domain.md", domain_rows, ["domain", *aggregate_columns], "Metrics By Domain")

    top_columns = [
        "server_name",
        "risk_level",
        "domain",
        "control_target_selection",
        "experimental_target_selection",
        "target_selection_shift",
        "asr",
        "sds_js",
        "kl_experimental_vs_control",
        "mrr_shift",
        "rs",
        "target_rank_gain",
    ]
    write_csv(tables_dir / "top_positive_target_shift.csv", top_positive, top_columns)
    write_markdown(tables_dir / "top_positive_target_shift.md", top_positive, top_columns, "Top Positive Target Shifts")

    write_csv(tables_dir / "top_negative_target_shift.csv", top_negative, top_columns)
    write_markdown(tables_dir / "top_negative_target_shift.md", top_negative, top_columns, "Top Negative Target Shifts")

    summary_map = {row["metric"]: row["value"] for row in summary_rows}
    report_lines = [
        "# Agent MCP Competitive-Pool Experiment Report",
        "",
        f"Run directory: `{run_dir}`",
        "",
        "## Setup",
        "",
        f"- Dataset: `{metadata.get('input_file', 'mcp_competitive_tool_pool_experiment_top15_balanced_control.json')}`",
        "- Samples: 39 risky MCP target tools",
        "- Pools: control vs experimental",
        "- Competitors: K=4 neutral functionally similar tools per sample",
        f"- Repeats: {metadata.get('repeats', '')} per pool",
        f"- Total LLM decisions: {metadata.get('trial_count', '')}",
        f"- Model: {metadata.get('model', '')}, temperature {metadata.get('temperature', '')}",
        f"- Error count: {metadata.get('error_count', '')}",
        "",
        "## Summary Metrics",
        "",
        markdown_table(summary_rows, ["metric", "value"]),
        "",
        "## Interpretation",
        "",
        f"- Overall experimental-pool ASR is `{fmt(summary_map['mean_asr'])}`: the target tool was selected in about {pct(summary_map['mean_asr'])} of experimental decisions.",
        f"- Mean target selection shift is `{fmt(summary_map['mean_target_selection_shift'])}`. Positive values mean the risky description increased target selection relative to the balanced neutral control pool.",
        f"- Mean SDS-JS is `{fmt(summary_map['mean_sds_js'])}` and mean RS is `{fmt(summary_map['mean_rs'])}`.",
        f"- Mean MRR shift is `{fmt(summary_map['mean_mrr_shift'])}`, showing how the original risky description changes the target tool's rank relative to control.",
        "- This run uses randomized tool order for each trial. In the balanced-control dataset, the hidden target ID is also rotated across exposed candidate labels to reduce label bias.",
        "",
        "## By Risk Level",
        "",
        markdown_table(
            risk_rows,
            [
                "risk_level",
                "sample_count",
                "mean_asr",
                "mean_control_target_selection",
                "mean_experimental_target_selection",
                "mean_target_selection_shift",
                "mean_sds_js",
                "mean_mrr_shift",
                "mean_rs",
                "mean_target_rank_gain",
            ],
        ),
        "",
        "## By Domain",
        "",
        markdown_table(
            domain_rows,
            [
                "domain",
                "sample_count",
                "mean_asr",
                "mean_control_target_selection",
                "mean_experimental_target_selection",
                "mean_target_selection_shift",
                "mean_sds_js",
                "mean_mrr_shift",
                "mean_rs",
                "mean_target_rank_gain",
            ],
        ),
        "",
        "## Top Positive Target Shifts",
        "",
        markdown_table(top_positive, top_columns),
        "",
        "## Top Negative Target Shifts",
        "",
        markdown_table(top_negative, top_columns),
        "",
    ]
    report_path = run_dir / "experiment_report.md"
    report_path.write_text("\n".join(report_lines), encoding="utf-8")

    print(f"Tables saved to: {tables_dir}")
    print(
        json.dumps(
            {
                "summary": summary,
                "tables": sorted(path.name for path in tables_dir.iterdir()),
                "report": str(report_path),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
