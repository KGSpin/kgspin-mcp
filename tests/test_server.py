"""The tools, called in-process, with a stand-in for the engine's runner (no model is loaded)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from kgspin_mcp import catalog as C
from kgspin_mcp.server import build_server

from .conftest import structured


def ready(catalog, flow_name, bundle_path):
    kind = "llm" if flow_name.startswith("agentic") else "deterministic"
    return {"pipeline": flow_name, "kind": kind, "models": [], "models_ready": True, "runnable_now": True,
            "llm_providers_usable": [], "why_not": "needs an LLM provider" if kind == "llm" else None}


@pytest.fixture
def call(state, monkeypatch):
    monkeypatch.setattr(C, "pipeline_status", ready)
    mcp = build_server(state)

    def _call(tool: str, **args) -> dict:
        return structured(asyncio.run(mcp.call_tool(tool, args)))
    return _call


def test_tools_listed(state) -> None:
    names = {t.name for t in asyncio.run(build_server(state).list_tools())}
    assert {"list_bundles", "list_pipelines", "extract", "list_edges", "list_entities", "trace_edge",
            "check_determinism", "get_schema_slice", "check_proposals", "validate_bundle",
            "describe_bundle", "extraction_status", "render_view", "compare_to_key", "export_graph"} <= names


def test_instructions_send_pictures_to_render_view(state) -> None:
    from kgspin_mcp.server import INSTRUCTIONS
    text = " ".join(INSTRUCTIONS.split())
    assert "use render_view" in text and "never draw a graph yourself" in text and "cited edge ids" in text


def test_missing_choices_are_offered(call) -> None:
    r = call("extract", paths=["documents"])
    assert r["status"] == "needs_choice" and r["missing"] == ["bundle", "pipeline"]
    assert {"financial", "twowiki"} <= {b["name"] for b in r["bundles"]}
    assert r["recommended_pipeline"] == "discovery_deep"
    assert len(r["documents_found"]) == 3
    r = call("extract", paths=["documents"], bundle="financial")
    assert r["missing"] == ["pipeline"] and "bundles" not in r


def test_argument_errors(call, workdir: Path) -> None:
    assert "unknown bundle" in call("extract", paths=["documents"], bundle="nope", pipeline="discovery_deep")["error"]
    assert "unknown pipeline" in call("extract", paths=["documents"], bundle="financial", pipeline="nope")["error"]
    assert "unknown document type" in call("extract", paths=["documents"], bundle="financial",
                                           pipeline="discovery_deep", document_type="memo")["error"]
    assert "outside the folders" in call("extract", paths=["/etc/hosts"], bundle="financial",
                                         pipeline="discovery_deep")["error"]
    assert "LLM pipelines only" in call("extract", paths=["documents"], bundle="financial",
                                        pipeline="discovery_deep", provider="gemini")["error"]


def test_llm_pipeline_without_provider_is_explained(call) -> None:
    r = call("extract", paths=["documents"], bundle="financial", pipeline="agentic_flash")
    assert r["status"] == "cannot_run"
    assert any("get_schema_slice" in x for x in r["alternatives"])
    for row in r["llm_backends"]:
        assert set(row) <= {"provider", "usable", "key_variable", "why_not"}


def test_missing_models_give_the_setup_command(state, monkeypatch) -> None:
    def missing(catalog, flow_name, bundle_path):
        return {"pipeline": flow_name, "kind": "deterministic", "models_ready": False, "runnable_now": False,
                "models": [{"name": "m", "downloaded": False}], "setup_command": C.MODEL_SETUP_COMMAND,
                "per_model_commands": ["huggingface-cli download m"]}
    monkeypatch.setattr(C, "pipeline_status", missing)
    r = structured(asyncio.run(build_server(state).call_tool(
        "extract", {"paths": ["documents"], "bundle": "financial", "pipeline": "discovery_deep"})))
    assert r["status"] == "models_missing" and r["run_this_once"] == "kgspin-quickstart --allow-model-download"


def test_extract_read_back_resume(call, fake_runner, state) -> None:
    args = {"paths": ["documents"], "bundle": "financial", "pipeline": "discovery_deep", "wait_seconds": 60}
    r = call("extract", **args)
    assert r["status"] == "complete" and r["how"] == "started", r
    assert r["summary"]["documents"] == 3 and r["summary"]["relationships"] == 3
    assert len(r["run_content_sha256"]) == 64
    run_id = r["run_id"]
    assert Path(r["documents"][0]["graph"]).is_file()
    assert call("extract", **args)["how"] == "reused"
    # a lost document graph: only that document runs again
    Path(r["documents"][1]["graph"]).unlink()
    again = call("extract", **args)
    assert again["how"] == "resumed" and again["run_content_sha256"] == r["run_content_sha256"]

    edges = call("list_edges", run_id=run_id, limit=2)
    assert edges["total"] == 3 and edges["returned"] == 2 and edges["next_offset"] == 2
    t = call("trace_edge", run_id=run_id, edge_id=edges["items"][0]["edge_id"])
    assert t["marked"].startswith("[[") and t["position"]["char_start"] == 0
    assert "error" in call("trace_edge", run_id=run_id, edge_id="nope")
    assert call("list_entities", run_id=run_id, type="COMPANY")["total"] == 6
    assert any(x["run_id"] == run_id for x in call("list_runs")["runs"])
    assert "error" in call("list_edges", run_id="../escape")


def test_check_determinism(call, fake_runner) -> None:
    r = call("check_determinism", paths=["documents/*.txt"], bundle="financial")
    assert r["identical"] is True
    assert r["run_1"]["run_id"] != r["run_2"]["run_id"]
    assert all(d["identical"] for d in r["documents"])
    assert "only deterministic" in call("check_determinism", paths=["documents"], bundle="financial",
                                        pipeline="agentic_flash")["error"]


def test_propose_and_check_round(call) -> None:
    doc = "documents/brindlewave-acquisition.txt"
    s = call("get_schema_slice", path=doc, bundle="financial", max_sentences=1)
    assert len(s["sentences"]) == 1
    r = call("check_proposals", path=doc, bundle="financial", text_digest=s["document"]["text_digest"],
             entities=[{"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems announced"},
                       {"name": "Quillmoor Analytics", "type": "COMPANY", "quote": "acquired Quillmoor Analytics"}],
             relationships=[{"subject": "Brindlewave Systems", "relationship": "acquired",
                             "object": "Quillmoor Analytics", "object_type": "COMPANY",
                             "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"}])
    assert "ASSISTANT-PROPOSED" in r["result_kind"]
    assert r["relationships"]["counts"]["quote_checked"] == 1
    t = call("trace_edge", run_id=r["run_id"], edge_id=r["relationships"]["quote_checked"][0]["edge_id"])
    assert "ASSISTANT-PROPOSED" in t["result_kind"] and t["marked"].startswith("[[Brindlewave")
    f = call("find_edges", relationship="acquired")
    assert f["total"] == 1 and "ASSISTANT-PROPOSED" in f["items"][0]["result_kind"]
    assert f["items"][0]["subject"]["entity_id"] and f["items"][0]["object"]["entity_id"]  # both ends: entities


def test_bundle_tools(call) -> None:
    import kgspin_blueprint as bp
    d = call("describe_bundle", bundle="financial")
    assert {r["relationship"] for r in d["relationships"]} >= {"acquired", "offers"}
    v = call("validate_bundle", path=str(bp.example_bundle("financial")))
    assert v["valid"] is True
    v = call("validate_bundle", path=str(bp.examples_dir() / "twowiki.yaml"))
    assert v["valid"] is True and v["lint_exit_code"] == 0
    b = call("list_bundles")
    assert b["default_document_type"] == "news_article" and "news_article" in b["document_types"]


def test_engine_refusal_is_reported(call, tmp_path, monkeypatch) -> None:
    script = tmp_path / "refusing_runner.py"
    script.write_text("import sys\nprint('REFUSING TO START: the bundle cannot be read', file=sys.stderr)\n"
                      "sys.exit(2)\n")
    monkeypatch.setattr("kgspin_mcp.runs.runner_path", lambda: script)
    r = call("extract", paths=["documents/tarnfield-divestiture.txt"], bundle="financial",
             pipeline="discovery_deep", wait_seconds=30)
    assert r["status"] == "failed"
    assert any("REFUSING TO START" in p for p in r["problems"])
    assert r["documents"][0]["status"] == "failed"
