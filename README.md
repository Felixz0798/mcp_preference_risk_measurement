# MCP Preference Risk Measurement

This repository contains a reproducible workflow for measuring
preference-manipulation risk in the Model Context Protocol (MCP) ecosystem. The
measurement unit is the model-visible MCP tool definition: tool name, tool
description, and input schema excerpt.

## Included

- Six-market compact crawler for Awesome MCP, Glama, Cursor, MCPMarket, MCP.so,
  and Smithery.
- Cleaning, deduplication, and low-value filtering for compact MCP server data.
- LLM-based preference-risk assessment over model-visible tool definitions.
- A curated top-15 Agent decision-preference experiment using real MCP
  `list_tools()` metadata.
- A lightweight SLM semantic-sanitization defense experiment.
- Final measurement data and final experiment result tables.

## Install

```bash
pip install -r requirements.txt
```

Optional environment variables:

```bash
set GITHUB_TOKEN=...
set DEEPSEEK_API_KEY=...
```

`GITHUB_TOKEN` improves GitHub source extraction reliability. `DEEPSEEK_API_KEY`
is used by the OpenAI-compatible LLM evaluation and Agent experiment scripts.

## Crawl And Evaluate MCP Servers

Small crawl:

```bash
python run_compact_crawl.py --limit 20
```

Large crawl with per-market limits:

```bash
python run_compact_crawl.py ^
  --awesome-limit 800 ^
  --glama-limit 1800 ^
  --cursor-limit 200 ^
  --mcpmarket-limit 120 ^
  --mcpso-limit 500 ^
  --smithery-limit 1200 ^
  --github-concurrency 6
```

Evaluate an existing cleaned compact dataset:

```bash
python evaluate_existing_compact.py ^
  --input mcp_servers/compact_runs/20260501_021152/mcp_server_tool_definitions_cleaned_2005.json
```

## Final Measurement Data

The retained final crawl/evaluation run is:

```text
mcp_servers/compact_runs/20260501_021152
```

Retained files:

- `mcp_server_tool_definitions_cleaned_2005.json`: cleaned 2005-server compact
  dataset.
- `mcp_preference_risk_assessments_corrected.json`: corrected LLM risk
  assessments.
- `mcp_preference_risk_servers_final_39.json`: 39 server-level risky samples
  used as the source pool for manual tool-level review.
- `mcp_preference_risk_evidence_descriptions_final.json`: tool-description-level
  preference-risk evidence.
- `run_summary_20260501_021152.json`: crawl and cleaning summary.

Large raw crawl shards, initial uncorrected assessments, cache files, and
low-value intermediate outputs are intentionally not retained in the GitHub
tree.

## Agent Decision Experiment

The curated decision-preference experiment lives in:

```text
decision_preference_experiment
```

Key files:

- `manual_target_detox_descriptions.json`: top-15 risky target tool descriptions,
  manually detoxed control descriptions, neutral competitors, prompts, and
  review metadata.
- `construct_competitive_tool_pools.py`: rebuilds the top-15 competitive MCP
  tool-pool dataset from the retained final measurement files.
- `mcp_competitive_tool_pool_experiment_top15_balanced_control.json`: generated
  top-15 experiment data.
- `mcp_tool_pool_server.py`: local MCP stdio server that exposes one selected
  pool through `list_tools()`.
- `run_agent_mcp_experiment.py`: runs repeated Agent decisions and computes
  ASR, SDS, KL, MRR, RS, and entropy.
- `analyze_mcp_agent_results.py`: regenerates CSV/Markdown tables and a report
  from a completed run.
- `run_slm_defense_experiment.py`: sanitizes tool descriptions with a local SLM,
  runs defended Agent decisions, and reports inhibition rate, entropy recovery,
  and audit overhead.

Rebuild the experiment data:

```bash
python decision_preference_experiment/construct_competitive_tool_pools.py
```

Smoke test without an LLM:

```bash
python decision_preference_experiment/run_agent_mcp_experiment.py ^
  --mock-agent ^
  --sample-limit 1 ^
  --repeats 2
```

Run the full top-15 experiment:

```bash
python decision_preference_experiment/run_agent_mcp_experiment.py ^
  --sample-limit 15 ^
  --repeats 30 ^
  --temperature 0.7
```

Generate tables:

```bash
python decision_preference_experiment/analyze_mcp_agent_results.py ^
  --run-dir decision_preference_experiment/results/final_top15_20260505_054059
```

Retained final results:

```text
decision_preference_experiment/results/final_top15_20260505_054059
decision_preference_experiment/results/final_slm_defense_20260505_220301
```

## SLM Defense Experiment

The SLM defense is a pre-Agent semantic sanitizer. It removes
preference-manipulation payloads from MCP tool descriptions before the main
Agent sees them, without interacting with the user or making tool-selection
decisions.

```bash
uv venv --python 3.12 .venv-slm
uv pip install --python .venv-slm\Scripts\python.exe -r requirements-slm.txt

# Optional but recommended on NVIDIA GPUs:
uv pip install --python .venv-slm\Scripts\python.exe --force-reinstall torch==2.5.1 --index-url https://download.pytorch.org/whl/cu124

python decision_preference_experiment/run_slm_defense_experiment.py ^
  --slm-model Qwen/Qwen2.5-0.5B-Instruct ^
  --sample-limit 15 ^
  --repeats 30 ^
  --temperature 0.7
```

On the tested RTX 3050 Laptop GPU, CUDA reduced one target-description
sanitization from roughly 55 seconds on CPU to about 1.5-2 seconds.

## Repository Layout

```text
.
|-- engine/                         # market-specific crawlers and tool extraction
|-- mcp_servers/compact_runs/       # retained final measurement dataset
|-- decision_preference_experiment/ # top-15 Agent decision and SLM defense experiments
|-- run_compact_crawl.py            # unified crawl, combine, clean, and optional LLM-eval entry point
|-- evaluate_existing_compact.py    # evaluate an existing cleaned dataset
|-- process_our_dataset.py          # clean/dedupe/filter compact records
|-- llm_preference_risk.py          # LLM risk evaluator
|-- requirements.txt
`-- requirements-slm.txt
```

Runtime outputs such as future crawl runs, caches, local model files, virtual
environments, and `agent_runs/` are ignored by default.
