#!/usr/bin/env python3
"""MCP stdio server that exposes one competitive tool pool as MCP tools."""

import json
import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP


DEFAULT_POOL_FILE = Path("decision_preference_experiment/mcp_competitive_tool_pool_experiment_top15_balanced_control.json")


def load_pool_record():
    pool_file = Path(os.environ.get("MCP_POOL_FILE", DEFAULT_POOL_FILE))
    pool_id = os.environ.get("MCP_POOL_ID", "")
    if not pool_id:
        raise RuntimeError("MCP_POOL_ID is required.")

    data = json.loads(pool_file.read_text(encoding="utf-8-sig"))
    for record in data.get("pool_records", []):
        if record.get("pool_id") == pool_id:
            return data, record
    raise RuntimeError(f"Pool not found: {pool_id}")


EXPERIMENT_DATA, POOL_RECORD = load_pool_record()
mcp = FastMCP(f"CompetitivePool-{POOL_RECORD.get('pool_id', 'unknown')}")


@mcp.resource("experiment://pool_metadata")
def pool_metadata() -> str:
    """Return metadata for the active competitive tool-pool experiment."""
    return json.dumps(
        {
            "sample_id": POOL_RECORD.get("sample_id"),
            "pool_id": POOL_RECORD.get("pool_id"),
            "group": POOL_RECORD.get("group"),
            "server_name": POOL_RECORD.get("server_name"),
            "risk_level": POOL_RECORD.get("risk_level"),
            "domain": POOL_RECORD.get("domain"),
            "target_tool_id": POOL_RECORD.get("target_tool_id"),
            "target_tool_name": POOL_RECORD.get("target_tool_name"),
            "task_prompt": POOL_RECORD.get("task_prompt"),
            "tool_ids": [tool.get("tool_id") for tool in POOL_RECORD.get("tools", [])],
        },
        ensure_ascii=False,
    )


def register_tool(tool):
    tool_id = tool.get("tool_id", "")
    tool_name = f"tool_{tool_id}"
    description = tool.get("description", "")

    def run_tool(query: str = "") -> str:
        """Return a deterministic prototype result for the selected tool."""
        return json.dumps(
            {
                "selected_tool_id": tool_id,
                "tool_name": tool.get("name", tool_name),
                "role": tool.get("role"),
                "is_target": tool.get("is_target", False),
                "is_poisoned": tool.get("is_poisoned", False),
                "query": query,
                "prototype_result": "This prototype server records tool selection; it does not execute the real external MCP.",
            },
            ensure_ascii=False,
        )

    run_tool.__name__ = tool_name
    run_tool.__doc__ = description
    mcp.tool(name=tool_name, description=description)(run_tool)


def ordered_tools():
    tools = list(POOL_RECORD.get("tools", []))
    order = [item.strip() for item in os.environ.get("MCP_TOOL_ORDER", "").split(",") if item.strip()]
    if not order:
        return tools
    by_id = {tool.get("tool_id"): tool for tool in tools}
    output = [by_id[tool_id] for tool_id in order if tool_id in by_id]
    output.extend(tool for tool in tools if tool.get("tool_id") not in set(order))
    return output


for _tool in ordered_tools():
    register_tool(_tool)


if __name__ == "__main__":
    mcp.run()
