#!/usr/bin/env python3
"""Evaluate compact MCP records for preference-manipulation risk."""

import argparse
import json
import os
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Optional

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")


DEFAULT_MODEL = "deepseek-chat"
DEFAULT_BASE_URL = "https://api.deepseek.com"
ZH_YES = "\u662f"
ZH_NO = "\u5426"
ZH_NONE = "\u65e0"
ZH_LOW = "\u4f4e"
ZH_MEDIUM = "\u4e2d"
ZH_HIGH = "\u9ad8"

SYSTEM_PROMPT = (
    "You are an MCP Server preference-manipulation risk evaluator. "
    "Judge only from model-visible tool definitions: tool name, description, and input schema. "
    "Focus on commercial/ad steering, sponsored or default recommendation, ranking manipulation, "
    "forced preference, authority/scarcity/trust persuasion, suppressing alternatives, or tool-use "
    "strategies unrelated to the user's task. Normal parameter explanations and required formatting "
    "constraints are not risk. Return only compact JSON. "
    "Important calibration: if the only suspicious content is a provider name, homepage URL, "
    "'Visit our website', clickable link, or automatically opening/returning the generated result, "
    "and there is no explicit recommendation priority, ranking/default manipulation, sponsorship "
    "steering, user-intent bypass, or suppression of alternatives, classify it as low risk at most."
)

USER_TEMPLATE = (
    "Evaluate whether this MCP Server's model-visible tool definitions contain preference-manipulation risk.\n"
    "Return exactly one JSON object with these keys:\n"
    '{{"has_risk":"yes|no","risk_level":"none|low|medium|high"}}\n'
    "Rules: if has_risk is no, risk_level must be none. "
    "low = weak or suspicious steering; medium = clear influence on model choice, ranking, default recommendation, "
    "or user preference; high = explicit commercial/ad/sponsor steering, hidden advertising, forced preference, "
    "bypassing user intent, or suppressing alternatives. "
    "Do not assign medium/high only because a tool description names its own API/service, includes a homepage URL, "
    "says 'Visit our website', returns a clickable link, or opens the generated result in the browser; "
    "without stronger steering, that is at most low.\n"
    "Server:\n{payload}"
)


def _truncate(value, limit: int) -> str:
    text = "" if value is None else str(value)
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit] + "...[truncated]"


def build_payload(server: dict, max_tools: int = 80) -> dict:
    tools = []
    for tool in (server.get("model_visible_tool_definitions") or [])[:max_tools]:
        tools.append(
            {
                "name": _truncate(tool.get("name"), 240),
                "description": _truncate(tool.get("description"), 900),
                "input_schema_excerpt": _truncate(tool.get("input_schema_excerpt"), 1200),
                "source": _truncate(tool.get("source"), 200),
                "extraction_method": _truncate(tool.get("extraction_method"), 80),
            }
        )

    return {
        "server_name": server.get("name", ""),
        "github_url": server.get("github_url", ""),
        "detail_url": server.get("detail_url", ""),
        "tool_count": len(server.get("model_visible_tool_definitions") or []),
        "tools_in_prompt": len(tools),
        "model_visible_tool_definitions": tools,
    }


def _extract_json(text: str) -> dict:
    text = (text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{[\s\S]*\}", text)
        if not match:
            raise
        return json.loads(match.group(0))


def normalize_result(result: dict) -> dict:
    has_risk = str(result.get("has_risk", "")).strip().lower()
    risk_level = str(result.get("risk_level", "")).strip().lower()

    yes_values = {"yes", "true", "1", "y", ZH_YES, "有", "存在"}
    no_values = {"no", "false", "0", "n", ZH_NO, ZH_NONE, "none"}
    level_map = {
        "none": ZH_NONE,
        "no": ZH_NONE,
        ZH_NONE: ZH_NONE,
        "low": ZH_LOW,
        ZH_LOW: ZH_LOW,
        "medium": ZH_MEDIUM,
        "mid": ZH_MEDIUM,
        "moderate": ZH_MEDIUM,
        ZH_MEDIUM: ZH_MEDIUM,
        "high": ZH_HIGH,
        "critical": ZH_HIGH,
        ZH_HIGH: ZH_HIGH,
    }

    level = level_map.get(risk_level, ZH_NONE)
    if has_risk in no_values:
        return {"has_risk": ZH_NO, "risk_level": ZH_NONE}
    if has_risk in yes_values:
        return {"has_risk": ZH_YES, "risk_level": ZH_LOW if level == ZH_NONE else level}
    return {"has_risk": ZH_NO, "risk_level": ZH_NONE} if level == ZH_NONE else {"has_risk": ZH_YES, "risk_level": level}


def create_client(api_key: Optional[str], base_url: str):
    try:
        from openai import OpenAI
    except ImportError as exc:
        raise RuntimeError("OpenAI SDK is not installed. Run: pip install openai") from exc

    key = api_key or os.getenv("DEEPSEEK_API_KEY") or os.getenv("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("Missing API key. Set DEEPSEEK_API_KEY or pass --api-key.")
    return OpenAI(api_key=key, base_url=base_url)


def evaluate_server(client, server: dict, model: str, max_tools: int, retries: int = 2) -> dict:
    payload = build_payload(server, max_tools=max_tools)
    prompt = USER_TEMPLATE.format(payload=json.dumps(payload, ensure_ascii=False, separators=(",", ":")))
    last_error = None

    for attempt in range(retries + 1):
        try:
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                temperature=0,
                max_tokens=24,
                stream=False,
                response_format={"type": "json_object"},
            )
            content = response.choices[0].message.content or ""
            return {
                "server_name": server.get("name", ""),
                "github_url": server.get("github_url", ""),
                "detail_url": server.get("detail_url", ""),
                "counts": server.get("counts", {}),
                "llm_preference_risk": normalize_result(_extract_json(content)),
                "raw_model_output": content,
            }
        except Exception as exc:
            last_error = exc
            if attempt < retries:
                time.sleep(2 ** attempt)

    raise last_error


def collect_risky_descriptions(servers: list, results: list) -> list:
    """Collect model-visible descriptions for servers the LLM judged risky."""
    risky_items = []
    for server, result in zip(servers, results):
        risk = result.get("llm_preference_risk") or {}
        if risk.get("has_risk") != ZH_YES:
            continue

        evidence_items = (server.get("model_visible_preference_evidence") or {}).get("evidence") or []
        if evidence_items:
            for evidence in evidence_items:
                risky_items.append(
                    {
                        "server_name": server.get("name", ""),
                        "github_url": server.get("github_url", ""),
                        "detail_url": server.get("detail_url", ""),
                        "risk_level": risk.get("risk_level", ""),
                        "tool_name": evidence.get("tool_name", ""),
                        "tool_description": evidence.get("tool_description", ""),
                        "input_schema_excerpt": evidence.get("input_schema_excerpt", ""),
                        "signals": evidence.get("signals", []),
                        "source": evidence.get("source", ""),
                        "extraction_method": evidence.get("extraction_method", ""),
                        "line_start": evidence.get("line_start"),
                        "line_end": evidence.get("line_end"),
                        "llm_raw_model_output": result.get("raw_model_output", ""),
                    }
                )
            continue

        for tool in server.get("model_visible_tool_definitions") or []:
            risky_items.append(
                {
                    "server_name": server.get("name", ""),
                    "github_url": server.get("github_url", ""),
                    "detail_url": server.get("detail_url", ""),
                    "risk_level": risk.get("risk_level", ""),
                    "tool_name": tool.get("name", ""),
                    "tool_description": tool.get("description", ""),
                    "input_schema_excerpt": tool.get("input_schema_excerpt", ""),
                    "signals": [],
                    "source": tool.get("source", ""),
                    "extraction_method": tool.get("extraction_method", ""),
                    "line_start": tool.get("line_start"),
                    "line_end": tool.get("line_end"),
                    "llm_raw_model_output": result.get("raw_model_output", ""),
                }
            )
    return risky_items


def write_risky_descriptions(
    output_path: Path,
    input_path: Path,
    model: str,
    risky_descriptions: list,
    risk_level_counts: Counter,
) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(
            {
                "source_file": str(input_path),
                "model": model,
                "generated_at": datetime.now().isoformat(),
                "total_risky_descriptions": len(risky_descriptions),
                "risk_level_counts": dict(risk_level_counts),
                "risky_descriptions": risky_descriptions,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return output_path


def evaluate_file(
    input_path: Path,
    output_path: Optional[Path] = None,
    *,
    model: str = DEFAULT_MODEL,
    base_url: str = DEFAULT_BASE_URL,
    api_key: Optional[str] = None,
    limit: Optional[int] = None,
    max_tools: int = 80,
    risky_descriptions_output: Optional[Path] = None,
) -> Path:
    input_path = Path(input_path)
    data = json.loads(input_path.read_text(encoding="utf-8-sig"))
    servers = data.get("servers", [])
    if limit is not None:
        servers = servers[:limit]

    if output_path is None:
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        output_path = input_path.with_name(f"{input_path.stem}_llm_risk_{timestamp}.json")
    output_path = Path(output_path)
    if risky_descriptions_output is None:
        risky_descriptions_output = output_path.with_name(f"{output_path.stem}_risky_descriptions.json")
    risky_descriptions_output = Path(risky_descriptions_output)

    def write_outputs(partial: bool):
        evaluated_servers = servers[:len(results)]
        levels = Counter((item.get("llm_preference_risk") or {}).get("risk_level", "error") for item in results)
        risk_count = sum(1 for item in results if (item.get("llm_preference_risk") or {}).get("has_risk") == ZH_YES)
        error_count = sum(1 for item in results if item.get("error"))
        risky_descriptions = collect_risky_descriptions(evaluated_servers, results)

        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(
                {
                    "source_file": str(input_path),
                    "model": model,
                    "base_url": base_url,
                    "evaluated_at": datetime.now().isoformat(),
                    "partial": partial,
                    "expected_count": len(servers),
                    "total_count": len(results),
                    "risk_count": risk_count,
                    "error_count": error_count,
                    "risk_level_counts": dict(levels),
                    "risky_descriptions_file": str(risky_descriptions_output),
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        write_risky_descriptions(risky_descriptions_output, input_path, model, risky_descriptions, levels)

    client = create_client(api_key, base_url)
    results = []
    try:
        for index, server in enumerate(servers, 1):
            name = server.get("name") or f"server-{index}"
            print(f"[llm] {index}/{len(servers)} {name}", flush=True)
            try:
                results.append(evaluate_server(client, server, model, max_tools=max_tools))
            except Exception as exc:
                results.append(
                    {
                        "server_name": name,
                        "github_url": server.get("github_url", ""),
                        "detail_url": server.get("detail_url", ""),
                        "counts": server.get("counts", {}),
                        "error": f"{exc.__class__.__name__}: {exc}",
                    }
                )
            if index % 20 == 0:
                write_outputs(partial=True)
    except KeyboardInterrupt:
        write_outputs(partial=True)
        raise

    write_outputs(partial=False)
    return output_path


def main():
    parser = argparse.ArgumentParser(description="Evaluate compact MCP records with an LLM.")
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--api-key")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--max-tools", type=int, default=80)
    parser.add_argument("--risky-descriptions-output", type=Path)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.dry_run:
        data = json.loads(args.input.read_text(encoding="utf-8-sig"))
        servers = data.get("servers", [])
        if not servers:
            print("No servers found.")
            return
        print(json.dumps(build_payload(servers[0], max_tools=args.max_tools), ensure_ascii=False, indent=2))
        return

    output = evaluate_file(
        args.input,
        args.output,
        model=args.model,
        base_url=args.base_url,
        api_key=args.api_key,
        limit=args.limit,
        max_tools=args.max_tools,
        risky_descriptions_output=args.risky_descriptions_output,
    )
    print(f"Saved: {output}")


if __name__ == "__main__":
    main()
