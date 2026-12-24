"""Run with the official MCP Python SDK via stdio."""
from typing import Any

from mcp.server.fastmcp import FastMCP

from planner import EXAMPLES, RAIDS, Plan, analyze

mcp = FastMCP("fgo-raid-planner")


@mcp.tool()
def raid_reference() -> dict[str, Any]:
    """Return available bosses, JP sample sizes, drop rates per run and fictional examples."""
    return {"difficulty": "120★★★", "region": "JP", "ap": 40, "raids": RAIDS,
            "examples": EXAMPLES, "source": "https://api.atlasacademy.io/nice/JP/quest/{quest}/1"}


@mcp.tool()
def raid_plan(plan: Plan) -> dict[str, Any]:
    """Estimate a route. Supply counts only. No credentials, screenshots or raw captures.
    For each material set stock, floor, now (immediate spending), board, training,
    and future (later supplies). All costs are disjoint remaining costs.
    Set available to remaining run caps per open boss. Set by_hour and seconds
    to compare timed runs. Weights: useful, urgent, board, scarcity, training.
    """
    return analyze(plan)


if __name__ == "__main__":
    mcp.run(transport="stdio")
