"""The README's walkthrough ("The demo, call by call") must work verbatim.

The fast test reads the walkthrough from the README and checks that every step names a tool the server has, with
argument names it takes, and refers only to earlier steps. The slow test (``pytest -m slow``; it runs the real
engine, so the models must be downloaded once) runs EVERY step, in order, over stdio with the MCP SDK's client
against the shipped demo documents, and fails when a step errors or its result no longer matches what the README
says it returns.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sys
from pathlib import Path

import pytest

from kgspin_mcp.server import build_server

from . import walkthrough as W
from .conftest import EXAMPLES


def test_the_walkthrough_names_real_tools_and_arguments(state) -> None:
    tools = {t.name: t for t in asyncio.run(build_server(state).list_tools())}
    steps = W.steps()
    assert len(steps) >= 10 and any(s["tool"] == "render_view" and "compare_runs" in s["arguments"] for s in steps)
    for s in steps:
        assert s["tool"] in tools, s
        params = set(tools[s["tool"]].inputSchema.get("properties", {}))
        assert set(s["arguments"]) <= params, (s["n"], set(s["arguments"]) - params)
        assert s["expect"], f"step {s['n']} documents no output"
        refs = [int(v.split(".", 1)[0][1:]) for v in json.dumps([s["arguments"], s["expect"]]).split('"')
                if v.startswith("$") and v[1:2].isdigit()]
        assert all(r < s["n"] for r in refs), (s["n"], refs)


async def _run_all(workdir: Path, state_dir: Path) -> list[tuple[dict, dict]]:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "kgspin_mcp", "--allow", str(workdir),
                                                                 "--state-dir", str(state_dir)],
                                   env=env, cwd=str(workdir))
    done: list[tuple[dict, dict]] = []
    results: dict[int, dict] = {}
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        for step in W.steps():
            res = await session.call_tool(step["tool"], W.resolve(step["arguments"], results))
            data = res.structuredContent
            if data is None:
                data = json.loads(res.content[0].text)
            data = data.get("result", data) if set(data) == {"result"} else data
            if res.isError:
                data = {"error": res.content[0].text if res.content else "error"}
            results[step["n"]] = data
            done.append((step, data))
            if "error" in data or W.failures(step, data, results):
                break                           # later steps depend on this one: report it, run no more
    return done


@pytest.mark.slow
def test_every_walkthrough_step_runs_verbatim_and_returns_what_the_readme_says(tmp_path: Path,
                                                                               real_models) -> None:
    from .test_e2e import _models_ready
    if not _models_ready():
        pytest.skip("models not downloaded; run `kgspin-quickstart --allow-model-download` once")
    work = tmp_path / "allowed"
    shutil.copytree(EXAMPLES, work / "documents")
    done = asyncio.run(_run_all(work, tmp_path / "state"))
    results = {s["n"]: r for s, r in done}
    for step, result in done:
        assert "error" not in result, f"step {step['n']} ({step['tool']}) failed: {result['error']}"
        bad = W.failures(step, result, results)
        assert not bad, f"step {step['n']} ({step['tool']}) no longer returns what the README says: {bad}"
