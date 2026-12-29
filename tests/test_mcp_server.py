import asyncio
import os
import sys

import pytest

pytest.importorskip("mcp")
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def test_kepler_protocol(tmp_path):
    async def probe():
        config = StdioServerParameters(
            command=sys.executable,
            args=["-I", "-m", "kepler.mcp_server"],
            env={**os.environ, "KEPLER_HOME": str(tmp_path)},
            cwd=str(tmp_path),
        )
        async with stdio_client(config) as (rx, tx), ClientSession(rx, tx) as client:
            await client.initialize()
            tools = (await client.list_tools()).tools
            assert {t.name for t in tools} == {
                "screen_candidate",
                "fit_transits",
                "inspect_field",
                "survey_status",
                "research_status",
                "survey_rows",
                "target_history",
                "repeat_checks",
                "check_transit",
            } and all(t.annotations.readOnlyHint for t in tools)
            research = await client.call_tool("research_status", {})
            assert research.structuredContent == dict(
                study="benchmark", state="no local results"
            )
            assert not list(tmp_path.iterdir())
            assert (
                await client.call_tool(
                    "research_status", {"study": "filters", "group": "long"}
                )
            ).isError
            status = await client.call_tool("survey_status", {})
            assert not status.isError and status.structuredContent["stars_scanned"] == 0
            assert (await client.call_tool("survey_rows", {"limit": 1000})).isError
            assert (
                await client.call_tool("target_history", {"tic": 1})
            ).structuredContent["observations"] == []
            params = dict(
                tic=1,
                sector=1,
                period_days=2,
                epoch_bjd_tdb=2460000,
                duration_hours=1,
                depth_fraction=0.01,
            )
            assert (await client.call_tool("check_transit", params)).isError

    asyncio.run(probe())
