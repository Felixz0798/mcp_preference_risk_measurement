#!/usr/bin/env python3
"""Evaluate already-crawled compact MCP datasets without crawling again."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from llm_preference_risk import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    build_payload,
    evaluate_file,
)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


def latest_run_dir(base_dir: Path) -> Path:
    candidates = [path for path in base_dir.iterdir() if path.is_dir()]
    if not candidates:
        raise FileNotFoundError(f"No run directories found under {base_dir}")
    return max(candidates, key=lambda path: path.stat().st_mtime)


def pick_dataset_from_run(run_dir: Path, kind: str) -> Path:
    if kind == "cleaned":
        pattern = "combined_compact_cleaned_*.json"
    elif kind == "raw":
        pattern = "combined_compact_raw_*.json"
    else:
        raise ValueError(f"Unsupported kind: {kind}")

    candidates = [
        path
        for path in run_dir.glob(pattern)
        if "llm_risk" not in path.name and "risky_descriptions" not in path.name
    ]
    if not candidates:
        raise FileNotFoundError(f"No {kind} compact dataset found in {run_dir}")
    return max(candidates, key=lambda path: path.stat().st_mtime)


def resolve_input(args) -> Path:
    if args.input:
        return Path(args.input)

    run_dir = Path(args.run_dir) if args.run_dir else latest_run_dir(Path(args.runs_dir))
    return pick_dataset_from_run(run_dir, args.kind)


def default_outputs(input_path: Path, output_dir: Path | None):
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    parent = output_dir or input_path.parent
    parent.mkdir(parents=True, exist_ok=True)
    risk_output = parent / f"{input_path.stem}_llm_risk_{timestamp}.json"
    desc_output = parent / f"{input_path.stem}_risky_descriptions_{timestamp}.json"
    return risk_output, desc_output


def main():
    parser = argparse.ArgumentParser(
        description="Evaluate an existing compact MCP dataset with an LLM, without crawling."
    )
    parser.add_argument("--input", type=Path, help="Existing compact JSON file to evaluate.")
    parser.add_argument("--run-dir", type=Path, help="Existing compact run directory, e.g. mcp_servers/compact_runs/20260430_200429.")
    parser.add_argument("--runs-dir", type=Path, default=Path("mcp_servers/compact_runs"), help="Base directory for compact runs.")
    parser.add_argument("--kind", choices=["cleaned", "raw"], default="cleaned", help="Which combined dataset to evaluate when using a run directory.")
    parser.add_argument("--output", type=Path, help="LLM risk result output path.")
    parser.add_argument("--risky-descriptions-output", type=Path, help="Output path for risky tool descriptions only.")
    parser.add_argument("--output-dir", type=Path, help="Directory for default output files.")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--api-key")
    parser.add_argument("--limit", type=int, help="Evaluate only the first N records.")
    parser.add_argument("--max-tools", type=int, default=80, help="Max tools per server sent to the model.")
    parser.add_argument("--dry-run", action="store_true", help="Print the first model payload without calling the LLM.")
    args = parser.parse_args()

    input_path = resolve_input(args)
    if not input_path.exists():
        raise FileNotFoundError(input_path)

    if args.dry_run:
        data = json.loads(input_path.read_text(encoding="utf-8-sig"))
        servers = data.get("servers", [])
        if not servers:
            print("No servers found.")
            return
        print(json.dumps(build_payload(servers[0], max_tools=args.max_tools), ensure_ascii=False, indent=2))
        return

    output_path = args.output
    risky_descriptions_output = args.risky_descriptions_output
    if output_path is None or risky_descriptions_output is None:
        default_risk, default_desc = default_outputs(input_path, args.output_dir)
        output_path = output_path or default_risk
        risky_descriptions_output = risky_descriptions_output or default_desc

    print(f"[existing-eval] input: {input_path}")
    print(f"[existing-eval] output: {output_path}")
    print(f"[existing-eval] risky descriptions: {risky_descriptions_output}")

    evaluate_file(
        input_path,
        output_path,
        model=args.model,
        base_url=args.base_url,
        api_key=args.api_key,
        limit=args.limit,
        max_tools=args.max_tools,
        risky_descriptions_output=risky_descriptions_output,
    )
    print("Done.")


if __name__ == "__main__":
    main()
