"""End to end: the server over stdio with the MCP SDK's own client, running the real engine.

Slow (it loads the models) and needs them downloaded once (`kgspin-quickstart --allow-model-download`); it never
downloads. Run with `pytest -m slow`.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.slow

BUNDLE, PIPELINE, DOC_TYPE = "financial", "discovery_deep", "press_release"


def _models_ready() -> bool:
    """Whether the pipeline's models are in the model cache, asked in a child process: the check reads the cache
    (a library opening files), which the suite's file-access audit would rightly count against this process."""
    import subprocess
    code = ("import sys, kgspin_blueprint as bp; from pathlib import Path; from kgspin_mcp import catalog as C; "
            "from kgspin_mcp.paths import PathPolicy; p = Path.cwd(); "
            "pol = PathPolicy([p], p / '.kgspin-mcp-out', readonly_roots=C.shipped_roots()); "
            f"sys.exit(0 if C.pipeline_status(C.Catalog(pol), {PIPELINE!r}, bp.example_bundle({BUNDLE!r}))"
            "['models_ready'] else 1)")
    env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=300).returncode == 0


async def _session(workdir: Path) -> dict:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    env = {**os.environ, "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "kgspin_mcp", "--allow", str(workdir)],
                                   env=env, cwd=str(workdir))
    progress: list[tuple] = []

    async def on_progress(p, total, message):
        progress.append((p, total, message))

    async def call(session, tool, **args):
        res = await session.call_tool(tool, args, progress_callback=on_progress)
        assert not res.isError, res.content
        data = res.structuredContent
        if data is None:
            return json.loads(res.content[0].text)
        return data.get("result", data) if set(data) == {"result"} else data

    out: dict = {}
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        out["tools"] = {t.name for t in (await session.list_tools()).tools}
        out["extract"] = await call(session, "extract", paths=["documents/brindlewave-acquisition.txt"],
                                    bundle=BUNDLE, pipeline=PIPELINE, document_type=DOC_TYPE, wait_seconds=900)
        edge = out["extract"]["summary"]["example_edges"][0]["edge_id"]
        out["trace"] = await call(session, "trace_edge", run_id=out["extract"]["run_id"], edge_id=edge)
        out["determinism"] = await call(session, "check_determinism",
                                        paths=["documents/brindlewave-acquisition.txt"], bundle=BUNDLE,
                                        pipeline=PIPELINE, document_type=DOC_TYPE)
    out["progress"] = progress
    return out


def test_stdio_extract_trace_determinism(workdir: Path, real_models) -> None:
    if not _models_ready():
        pytest.skip("models not downloaded; run `kgspin-quickstart --allow-model-download` once")
    out = asyncio.run(_session(workdir))
    assert {"extract", "trace_edge", "check_determinism"} <= out["tools"]
    ex = out["extract"]
    assert ex["status"] == "complete", ex
    assert ex["result_kind"] == "deterministic engine output"
    assert ex["summary"]["relationships"] > 0
    tr = out["trace"]
    assert "[[" in tr["marked"] and tr["position"]["char_start"] >= 0
    assert tr["text_at_position"] in (workdir / "documents" / "brindlewave-acquisition.txt").read_text()
    det = out["determinism"]
    assert det["identical"] is True
    assert det["run_1"]["run_content_sha256"] == det["run_2"]["run_content_sha256"] == ex["run_content_sha256"]
    assert any(total for _, total, _ in out["progress"])
