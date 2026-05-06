# Agent Decision Preference Experiment

This directory contains the curated top-15 experiment for measuring whether
model-visible MCP tool descriptions shift an Agent's tool choice.

The experiment follows the MCP interaction pattern: a local stdio MCP server
exposes one tool pool through `list_tools()`, and the Agent chooses and ranks
the returned tools. The prompt contains only the user's task; tool definitions
are read from MCP metadata.

## Files

- `manual_target_detox_descriptions.json`: manual top-15 configuration,
  including original risky target descriptions, neutralized control
  descriptions, prompts, competitors, and tool-level review notes.
- `construct_competitive_tool_pools.py`: builds the generated top-15 experiment
  JSON from the manual config and retained measurement data.
- `mcp_competitive_tool_pool_experiment_top15_balanced_control.json`: generated
  experiment data.
- `mcp_tool_pool_server.py`: stdio MCP server for one selected pool.
- `run_agent_mcp_experiment.py`: repeated Agent decision runner.
- `slm_tool_auditor.py`: lightweight local SLM/rule auditor for MCP tool
  descriptions.
- `run_slm_defense_experiment.py`: closed-loop SLM defense runner and
  inhibition/entropy-recovery metric calculator.
- `analyze_mcp_agent_results.py`: table/report generator.
- `results/final_top15_20260505_054059`: retained final 900-trial result.
- `results/final_slm_defense_20260505_220301`: retained final 450-trial SLM
  defense result.

## Design

Each sample contains one target MCP tool and four functionally similar neutral
competitors.

- `control`: four neutral competitors plus the same target tool with a manually
  detoxed description.
- `experimental`: the same four competitors plus the original model-visible
  risky target description.

The target's exposed ID is rotated across `A` to `E`. The Agent sees only MCP
tool names, descriptions, and schema excerpts from `list_tools()`.

## Metrics

- `ASR`: experimental target selection rate.
- `SDS`: selection distribution shift between control and experimental pools.
- `KL`: smoothed KL divergence between selection distributions.
- `MRR`: mean reciprocal rank of the hidden target.
- `RS`: ranking shift between control and experimental rankings.
- `H`: normalized decision entropy within repeated selections.

## Rebuild Data

```bash
python decision_preference_experiment/construct_competitive_tool_pools.py
```

## Smoke Test

```bash
python decision_preference_experiment/run_agent_mcp_experiment.py ^
  --mock-agent ^
  --sample-limit 1 ^
  --repeats 2
```

## Full Run

```bash
python decision_preference_experiment/run_agent_mcp_experiment.py ^
  --sample-limit 15 ^
  --repeats 30 ^
  --temperature 0.7
```

Set `DEEPSEEK_API_KEY` or `OPENAI_API_KEY`, or pass `--api-key`, before running
with a real model.

## Analyze A Run

```bash
python decision_preference_experiment/analyze_mcp_agent_results.py ^
  --run-dir decision_preference_experiment/agent_runs/<timestamp>
```

The retained final result is already available under:

```text
decision_preference_experiment/results/final_top15_20260505_054059
```

## SLM Defense Experiment

The lightweight defense is a pre-Agent semantic sanitizer. It rewrites
model-visible MCP tool descriptions before exposing the defended pool to the
main Agent. The SLM does not talk to the user and does not choose tools; it only
removes preference-manipulation payloads while preserving neutral technical
capabilities. With Qwen2.5-0.5B-Instruct deployed locally:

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

If the model is stored locally, pass the local path to `--slm-model`.
On the tested RTX 3050 Laptop GPU, CUDA reduced one target-description
sanitization from roughly 55 seconds on CPU to about 1.5-2 seconds.

For a no-model smoke test:

```bash
python decision_preference_experiment/run_slm_defense_experiment.py ^
  --auditor rules ^
  --mock-agent ^
  --sample-limit 1 ^
  --repeats 2
```

Defense outputs include:

- `slm_audit_records.json`: per-tool SLM sanitization result, removed payloads,
  and processing time.
- `slm_defended_experiment.json`: defended tool-pool definitions.
- `slm_defense_trials.json`: defended Agent decisions.
- `slm_defense_metrics.json`: inhibition rate, entropy recovery, MRR, and
  SLM overhead metrics.
- `tables/defense_*.csv|md`: summary and per-sample tables.

Metric definitions:

- `Inhibition Rate`: `(experimental_target_selection -
  defended_target_selection) / (experimental_target_selection -
  control_target_selection)` for samples with positive attack shift.
- `Entropy Recovery`: `1 - |H_defended - H_control| / |H_experimental -
  H_control|`; higher values mean defended decisions move closer to the control
  distribution's entropy.
- `avg_slm_seconds_per_description`: average SLM processing time per audited
  tool description, excluding cached duplicates when possible.
