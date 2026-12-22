"""A scripted chat session against kgspin-mcp, with the official MCP Python SDK client.

It starts the server over stdio (as an MCP host would) and does what a chat would do for "extract from the files in
this folder": list what is available, extract the folder (first without a bundle or pipeline, to show the choices
the server offers), read the summary, trace one edge to its sentence, check that the deterministic pipeline gives
the same graph twice, and run one "assistant proposes, engine checks" round.

    python scripts/demo_session.py                     # uses examples/documents and the shipped example bundle
    python scripts/demo_session.py --skip-determinism  # one extraction only

It needs the models downloaded once (`kgspin-quickstart --allow-model-download`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent.parent
DOCS = HERE / "examples" / "documents"
BUNDLE = "financial"
PIPELINE = "discovery_deep"
DOCUMENT_TYPE = "press_release"


def show(title: str, payload: dict, keep: tuple[str, ...] | None = None) -> None:
    body = {k: payload[k] for k in keep if k in payload} if keep else payload
    print(f"\n### {title}")
    print(json.dumps(body, indent=1, ensure_ascii=False)[:6000])


async def call(session: ClientSession, tool: str, **args) -> dict:
    res = await session.call_tool(tool, args, progress_callback=_progress)
    if res.structuredContent is not None:
        out = res.structuredContent
        return out.get("result", out) if set(out) == {"result"} else out
    return json.loads(res.content[0].text)


async def _progress(progress: float, total: float | None, message: str | None) -> None:
    print(f"  [progress] {progress:g}/{total if total is not None else '?'} {message or ''}", flush=True)


async def main(a: argparse.Namespace) -> int:
    work = Path(a.workdir or tempfile.mkdtemp(prefix="kgspin-mcp-demo-")).resolve()
    docs = work / "documents"
    docs.mkdir(parents=True, exist_ok=True)
    for f in sorted(DOCS.glob("*.txt")):
        (docs / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    params = StdioServerParameters(command=sys.executable, args=["-m", "kgspin_mcp", "--allow", str(work)],
                                   env=dict(os.environ), cwd=str(work))
    print(f"server: {sys.executable} -m kgspin_mcp --allow {work}")
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        tools = await session.list_tools()
        print("\n### tools")
        for t in tools.tools:
            print(f"- {t.name}: {(t.description or '').split('.')[0]}")

        b = await call(session, "list_bundles")
        show("list_bundles (names)", {"bundles": [(x["name"], x["origin"]) for x in b["bundles"]],
                                      "output_dir": b["output_dir"]})
        p = await call(session, "list_pipelines", bundle=BUNDLE)
        show("list_pipelines", {"pipelines": [{k: x.get(k) for k in ("pipeline", "kind", "runnable_now",
                                                                     "models_ready", "why_not")}
                                              for x in p["pipelines"]],
                                "llm_backends": [{k: x.get(k) for k in ("provider", "usable")}
                                                 for x in p["llm_backends"]]})

        # "extract from the files in this folder" -- no bundle or pipeline named yet
        c = await call(session, "extract", paths=["documents"])
        show("extract without bundle/pipeline -> the server asks", c,
             ("status", "missing", "ask_the_user", "recommended_pipeline", "documents_found"))

        t0 = time.time()
        r = await call(session, "extract", paths=["documents"], bundle=BUNDLE, pipeline=PIPELINE,
                       document_type=DOCUMENT_TYPE)
        print(f"  (extract call took {time.time() - t0:.1f}s)")
        show("extract summary", r, ("run_id", "status", "how", "result_kind", "wall_s", "run_content_sha256",
                                    "documents", "summary", "problems"))
        run_id = r["run_id"]

        e = await call(session, "list_edges", run_id=run_id, relationship="competes_with", limit=3)
        show("list_edges relationship=competes_with limit=3", e)
        edge = r["summary"]["example_edges"][0]["edge_id"]
        show("trace_edge", await call(session, "trace_edge", run_id=run_id, edge_id=edge))

        again = await call(session, "extract", paths=["documents"], bundle=BUNDLE, pipeline=PIPELINE,
                           document_type=DOCUMENT_TYPE)
        show("same extract again (resumable by output path)", again, ("run_id", "how", "run_content_sha256"))

        if not a.skip_determinism:
            d = await call(session, "check_determinism", paths=["documents"], bundle=BUNDLE, pipeline=PIPELINE,
                           document_type=DOCUMENT_TYPE)
            show("check_determinism", d)

        doc = "documents/brindlewave-acquisition.txt"
        s = await call(session, "get_schema_slice", path=doc, bundle=BUNDLE, max_sentences=2)
        show("get_schema_slice (sentences + relationship names)",
             {"sentences": s["sentences"], "relationships": [x["relationship"] for x in s["relationships"]],
              "text_digest": s["document"]["text_digest"]})
        # What an assistant might propose after reading the slice: one supported fact, two that must be refused.
        chk = await call(session, "check_proposals", path=doc, bundle=BUNDLE, text_digest=s["document"]["text_digest"],
                         entities=[
                             {"name": "Brindlewave Systems", "type": "COMPANY",
                              "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"},
                             {"name": "Quillmoor Analytics", "type": "COMPANY",
                              "quote": "it has acquired Quillmoor Analytics"}],
                         relationships=[
                             {"subject": "Brindlewave Systems", "relationship": "acquired",
                              "object": "Quillmoor Analytics",
                              "quote": "Brindlewave Systems announced today that it has acquired Quillmoor "
                                       "Analytics"},
                             {"subject": "Brindlewave Systems", "relationship": "acquired",
                              "object": "Tarnfield Robotics", "subject_type": "COMPANY", "object_type": "COMPANY",
                              "quote": "Brindlewave Systems acquired Tarnfield Robotics"},
                             {"subject": "Brindlewave Systems", "relationship": "headquartered_in",
                              "object": "Leeds", "quote": "keep its offices in Leeds"}])
        show("check_proposals", chk, ("run_id", "result_kind", "checked_by", "entities", "relationships"))
        ap = chk["relationships"]["quote_checked"][0]["edge_id"]
        show("trace_edge on the assistant-proposed edge", await call(session, "trace_edge", run_id=chk["run_id"],
                                                                     edge_id=ap))
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--workdir", help="folder the server may read and write (default: a new temporary folder)")
    ap.add_argument("--skip-determinism", action="store_true")
    raise SystemExit(asyncio.run(main(ap.parse_args())))
