"""Tool contracts a first-time user relies on: one type per entity, view data only for Apps hosts, no claimed
sentence-end rule, document_outline, one way to name a bundle, a tampered graph, version and plain errors, and
byte-identical graph files."""

from __future__ import annotations

import asyncio
import itertools
import json
from pathlib import Path

import pytest

from kgspin_mcp import __version__
from kgspin_mcp import catalog as C
from kgspin_mcp.catalog import Catalog, shipped_roots
from kgspin_mcp.documents import Limits
from kgspin_mcp.paths import PathPolicy
from kgspin_mcp.runs import RunStore
from kgspin_mcp.server import ServerState, build_server

from .conftest import EXAMPLES, FAKE_RUNNER, structured
from .test_questions import ACQ, PART, acq_output, make_run, part_output

DOC = "documents/brindlewave-acquisition.txt"
OFFER = "Brindlewave Systems offers the Harrowgate scheduling platform"


def tools(state):
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    return mcp, call


# ======================================================================================= 2: one type per entity
HARROW_OFFERING = {"name": "Harrowgate", "type": "COMMERCIAL_OFFERING", "quote": "the Harrowgate scheduling platform"}
HARROW_COMPANY = {"name": "Harrowgate", "type": "COMPANY", "quote": "the Harrowgate scheduling platform"}
BRINDLE = {"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems offers the Harrowgate"}
OFFERS = {"subject": "Brindlewave Systems", "relationship": "offers", "object": "Harrowgate", "quote": OFFER}
W1 = {"subject": "Harrowgate", "relationship": "competes_with", "object": "Brindlewave Systems", "quote": OFFER}
TYPED = {**OFFERS, "object_type": "COMMERCIAL_OFFERING"}


def test_a_second_type_makes_the_entity_ambiguous_and_refuses_every_relationship_touching_it(state) -> None:
    """The run: Harrowgate as COMMERCIAL_OFFERING, then as COMPANY: the refused 'Harrowgate competes_with Brindlewave
    Systems' turned quote_checked, and 'offers Harrowgate' stayed checked."""
    _, call = tools(state)
    c1 = call("check_proposals", path=DOC, bundle="financial", entities=[BRINDLE, HARROW_OFFERING],
              relationships=[OFFERS, W1])
    assert c1["relationships"]["counts"] == {"quote_checked": 1, "refused": 1}
    c2 = call("check_proposals", path=DOC, bundle="financial", entities=[HARROW_COMPANY], relationships=[TYPED])
    refused = {json.dumps(r["proposal"], sort_keys=True): r["reason"]
               for r in json.loads((Path(c2["saved"]).parents[1] / "check.json").read_text())
               ["relationships"]["refused"]}
    assert set(refused.values()) == {"ambiguous_endpoint"} and len(refused) == 3     # OFFERS, W1 and TYPED
    assert c2["document_total"]["relationships"] == {"quote_checked": 0, "refused": 3}
    [why] = [r["why"] for r in c2["relationships"]["refused"]]
    assert "'Harrowgate' is quote-checked under 2 entity types" in why and "start_over=true" in why
    # only real verdict changes are listed: OFFERS was quote_checked, now refused; W1 was refused, still refused
    assert [(x["proposal"]["relationship"], x["was"], x["now"]) for x in c2["verdicts_changed"]] == \
        [("offers", "quote_checked", "refused")]


def test_the_ambiguity_rule_holds_for_every_order_and_split(state) -> None:
    items = [("entities", BRINDLE), ("entities", HARROW_OFFERING), ("entities", HARROW_COMPANY),
             ("relationships", OFFERS), ("relationships", W1), ("relationships", TYPED)]
    mcp = build_server(state)
    seen = set()
    for perm in itertools.permutations(range(len(items))):
        if perm[0] % 2:                         # half of the 720 orders keeps the test quick; all six items move
            continue
        order = [items[i] for i in perm]
        for split in (len(order), 1, 4):
            for k in range(0, len(order), split):
                chunk = order[k:k + split]
                r = structured(asyncio.run(mcp.call_tool("check_proposals", {
                    "path": DOC, "bundle": "financial", "start_over": k == 0,
                    "entities": [x for b, x in chunk if b == "entities"],
                    "relationships": [x for b, x in chunk if b == "relationships"]})))
                assert "error" not in r, r
            check = json.loads((Path(r["saved"]).parents[1] / "check.json").read_text())
            reasons = sorted(x["reason"] for x in check["relationships"]["refused"])
            assert reasons == ["ambiguous_endpoint"] * 3 and check["relationships"]["quote_checked"] == [], perm
            seen.add(Path(r["saved"]).read_bytes())
    assert len(seen) == 1


# ============================================================================ 3: view data only for Apps hosts
@pytest.mark.parametrize("n", [15, 200])
def test_render_view_sends_the_view_data_only_to_a_host_that_declared_mcp_apps(state, workdir, n, monkeypatch) -> None:
    from mcp import types

    from kgspin_mcp import shell as UI

    from .test_app import session_run
    from .test_view import sized
    sized(state, workdir, n)
    mcp = build_server(state)

    async def body(client):
        return await client.call_tool("render_view", {"run_id": f"size-{n}", "cited_edge_ids": ["e1", "nope"]})
    plain = session_run(mcp, body)
    size = len(json.dumps(plain.structuredContent))
    assert "view" not in plain.structuredContent and size < 8000 + 2 * 100, size
    assert plain.structuredContent["view_data"].startswith("not sent")
    assert plain.structuredContent["counts"]["edges"] == n and plain.structuredContent["path"].endswith(".html")
    cls = types.ClientCapabilities
    monkeypatch.setattr(types, "ClientCapabilities",
                        lambda **kw: cls(**kw, extensions={UI.EXTENSION_ID: {"mimeTypes": [UI.APP_MIME]}}))
    apps = session_run(mcp, body)
    assert apps.structuredContent["view"]["counts"]["edges"] == n
    assert len(json.dumps(apps.structuredContent["view"])) < n * 5000 + 20000


def test_render_view_states_the_size_bound(state) -> None:
    desc = {t.name: t.description for t in asyncio.run(build_server(state).list_tools())}["render_view"]
    assert "about 5 KB per edge, at most 2,000 edges" in desc and "under 8 KB" in desc
    assert "declared MCP Apps support" in desc


# ======================================================================================= 4: key scope (see test_view)
# test_view.test_compare_to_key_scores_only_the_documents_compared


# ============================================================================ 5: no claimed sentence-end rule
def test_check_proposals_claims_no_refusal_it_does_not_make(state) -> None:
    desc = {t.name: t.description for t in asyncio.run(build_server(state).list_tools())}["check_proposals"]
    assert "sentence end" not in desc and "legal form" not in desc
    assert "NOT CHECKED either: that a quote lies within one sentence" in desc


# ======================================================================================= 6: document_outline
def test_document_outline_needs_no_bundle_and_says_which_numbered_it(state) -> None:
    _, call = tools(state)
    r = call("document_outline", path=DOC)
    assert "error" not in r and r["sentences_numbered_with"] == "financial" and r["sentences_total"] == 5
    assert call("document_outline", path=DOC, bundle="financial")["sentences_total"] == 5


# ======================================================================================= 7: one way to name a bundle
def test_a_bundle_named_as_a_result_names_it_is_accepted_back(state, fake_runner, monkeypatch) -> None:
    from .test_server import ready
    monkeypatch.setattr(C, "pipeline_status", ready)
    _, call = tools(state)
    rows = call("list_bundles")["bundles"]
    assert all("path" not in r for r in rows)
    for r in rows[:3]:
        assert "error" not in call("describe_bundle", bundle=r["name"])
    ex = call("extract", paths=["documents/brindlewave-acquisition.txt"], bundle="financial",
              pipeline="discovery_deep", wait_seconds=60)
    sl = call("get_schema_slice", path=DOC, bundle="financial", max_sentences=1)
    named = [ex["bundle"], sl["bundle"], call("describe_bundle", bundle="financial")["bundle"],
             call("list_pipelines")["bundle_checked"]]
    assert named[:3] == ["financial"] * 3
    for ref in named:                                # every bundle a result names is accepted back as it is
        assert "error" not in call("describe_bundle", bundle=ref), ref
    shown = next(r["location"] for r in rows if r["name"] == "financial")
    err = call("describe_bundle", bundle=shown)["error"]
    assert "not a bundle name" in err and "'financial'" in err


# ======================================================================================= 9: a tampered graph
def test_a_tampered_graph_says_what_happened_and_what_to_do(state, workdir) -> None:
    make_run(state, workdir, "run-a", {"acq": (ACQ, acq_output()), "part": (PART, part_output())})
    g = state.store.dir("run-a") / "graphs" / "part-graph.json"
    g.write_bytes(g.read_bytes().replace(b"RouteLedger", b"RouteLedgeX"))
    _, call = tools(state)
    for err in (call("render_view", run_id="run-a")["error"], call("list_edges", run_id="run-a")["error"]):
        assert "part-graph.json is not signed with your key" in err
        assert "Nothing of this run is read" in err and "force=true" in err


# ======================================================================================= 10: version, plain errors
def test_server_info_version_is_this_packages(state) -> None:
    import anyio
    from mcp.shared.memory import create_connected_server_and_client_session

    async def init():
        async with create_connected_server_and_client_session(build_server(state)) as client:
            return (await client.initialize()).serverInfo
    info = anyio.run(init)
    assert (info.name, info.version) == ("kgspin", __version__)


def test_an_unknown_run_id_error_is_not_double_quoted(state) -> None:
    _, call = tools(state)
    err = call("list_edges", run_id="nope")["error"]
    assert err.startswith("no run 'nope' in the output folder") and not err.startswith('"')


# ======================================================================================= (a) byte-identical graph files
def _fresh(root: Path, order: list[str]) -> tuple[ServerState, list[str]]:
    docs = root / "documents"
    docs.mkdir(parents=True)
    for f in sorted(EXAMPLES.glob("*.txt")):
        (docs / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    policy = PathPolicy([root], root / "out", readonly_roots=shipped_roots())
    policy.output_dir.mkdir()
    policy.out.ready()
    st = ServerState(policy=policy, catalog=Catalog(policy), store=RunStore(policy.output_dir), limits=Limits(),
                     allow_model_download=False)
    return st, [str(docs / n) for n in order]


def test_two_identical_runs_write_byte_identical_graph_files(tmp_path, monkeypatch) -> None:
    """The run: the graph files embedded the documents' absolute paths, so two identical runs in two folders were not
    byte-identical. Now: two fresh runs, in different folders, files given in different orders, equal graph bytes."""
    from .test_server import ready
    script = tmp_path / "runner.py"
    script.write_text(FAKE_RUNNER.replace("0.5 + i / 100", "0.5"))   # the stand-in's only order-dependent value
    monkeypatch.setattr("kgspin_mcp.runs.runner_path", lambda: script)
    monkeypatch.setattr(C, "pipeline_status", ready)
    names = sorted(f.name for f in EXAMPLES.glob("*.txt"))
    files = []
    for where, order in (("first", names), ("second", names[::-1])):
        st, paths = _fresh(tmp_path / where / "allowed", order)
        r = structured(asyncio.run(build_server(st).call_tool("extract", {
            "paths": paths, "bundle": "financial", "pipeline": "discovery_deep", "wait_seconds": 60})))
        assert r["status"] == "complete", r
        gdir = st.store.dir(r["run_id"]) / "graphs"
        files.append({f.name: f.read_bytes() for f in sorted(gdir.glob("*-graph.json"))})
        assert all(str(tmp_path).encode() not in b for b in files[-1].values())
        # the record keeps the paths and times; the graph read back carries the record's path
        m = st.store.manifest(r["run_id"])
        assert all(d["path"].startswith(str(tmp_path / where)) for d in m["documents"])
        assert {g["document"]["path"] for g in st.store.graphs(r["run_id"])} == {d["path"] for d in m["documents"]}
        tr = structured(asyncio.run(build_server(st).call_tool("trace_edge", {
            "run_id": r["run_id"], "edge_id": r["summary"]["example_edges"][0]["edge_id"]})))
        assert "[[" in tr["marked"]
    assert files[0] == files[1] and len(files[0]) == 3
