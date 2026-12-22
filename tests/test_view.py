"""render_view, compare_to_key and export_graph over hand-written run outputs (no engine, no model), plus synthetic
graphs of 15, 50 and 200 edges, and the MCP App wrapper of the report."""

from __future__ import annotations

import asyncio
import csv
import hashlib
import io
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import kgspin_blueprint as bp
import pytest

from kgspin_mcp import graph as G
from kgspin_mcp import shell as UI
from kgspin_mcp import view as V
from kgspin_mcp.server import build_server

from .conftest import structured, view_of
from .test_questions import ACQ, PART, acq_output, make_run, part_output

JS = UI.JS


@pytest.fixture
def call(state, workdir):
    make_run(state, workdir, "run-a", {"acq": (ACQ, acq_output()), "part": (PART, part_output())})
    mcp = build_server(state)

    def _call(tool: str, **args) -> dict:
        return structured(asyncio.run(mcp.call_tool(tool, args)))
    return _call


def raw_block(page: str) -> str:
    m = re.search(r'<script type="application/json" id="kgspin-data" data-sha256="[0-9a-f]{64}">(.*?)</script>',
                  page, re.S)
    assert m
    return m.group(1)


def page_of(r: dict) -> str:
    """The standalone file render_view wrote."""
    assert "error" not in r, r
    return Path(r["path"]).read_text(encoding="utf-8")


def view(r: dict) -> dict:
    """The view data of a render_view result: in the saved file (what an MCP Apps host gets in the result too)."""
    page = page_of(r)
    d = view_of(r)
    assert V.data_block(d) == raw_block(page) and "view" not in r     # no MCP Apps declared: no view data sent
    return d


def assert_self_contained(page: str) -> None:
    low = page.lower()
    for bad in ("http://", "https://", "//cdn", "@import", "<link", "<iframe", "url(http", "fetch(",
                "xmlhttprequest", "<img"):
        assert bad not in low, bad
    for attr in re.findall(r"<[^<>]*?\s(?:src|href)\s*=\s*[\"']?([^\"' >]*)", page, re.I):
        assert attr.startswith("#") or attr.startswith("data:"), attr


# ------------------------------------------------------------------------------------------ R1
def test_render_is_deterministic_self_contained_and_complete(call, state) -> None:
    a = call("render_view")
    page = page_of(a)
    b = call("render_view")
    assert page_of(b) == page and a["view_sha256"] == b["view_sha256"] and view(a) == view(b)
    assert_self_contained(page)
    assert f'data-sha256="{a["view_sha256"]}"' in page and a["bytes"] == len(page.encode("utf-8"))
    assert Path(a["path"]).parent == state.policy.output_dir / "reports" and "html" not in a
    data = view(a)
    # every edge of the runs is in the data block, with exactly what trace_edge returns for it
    want = {(g["document"]["label"], e["id"]) for g in state.store.graphs("run-a") for e in g["edges"]}
    assert {(e["document"], e["edge_id"]) for e in data["edges"]} == want
    for e in data["edges"]:
        t = call("trace_edge", run_id=e["run_id"], edge_id=e["edge_id"])
        assert t.pop("untrusted_text") and e["trace"] == t
    assert data["counts"]["edges"] == 5 and dict(data["summary"])["edges"] == "5 (5 engine)"
    # name groups: Brindlewave Systems appears in two documents and is one node
    brind = [n for n in data["nodes"] if n["name"] == "Brindlewave Systems"]
    assert len(brind) == 1 and brind[0]["members_total"] == 2 and brind[0]["grouped_by"] == "name"
    assert "not entity resolution" in page and "Written by the assistant" in JS
    assert data["runs"][0]["cost_and_network"] is None and data["runs"][0]["determinism"] is None
    assert dict(data["summary"])["same result twice"] == "not checked"
    assert a["path"] in a["_text"] and "did not declare MCP Apps" in a["_text"]


def test_renderer_writes_text_never_markup() -> None:
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
        assert bad not in JS, bad
    assert "textContent" in JS and "key:false" in JS        # key marks start hidden


def test_include_html_returns_the_same_page(call) -> None:
    r = call("render_view", include_html=True)
    assert r["html"] == page_of(r)


def test_layout_is_layered_and_stable(call) -> None:
    data = view(call("render_view"))
    lay = data["layout"]
    assert lay["rule"] == V.LAYOUT_RULE and lay["leaves_shown"] is True
    by_name = {n["name"]: n for n in data["nodes"]}
    # acquired is directed: the acquirer sits in an earlier column than what it acquired
    assert by_name["Brindlewave Systems"]["column"] < by_name["Quillmoor Analytics"]["column"]
    for e in data["edges"]:
        assert e["path"].startswith("M") and len(e["mid"]) == 2
    for n in data["nodes"]:
        assert len(n["box"]) == 4 and float(n["box"][2]) > 0


def test_run_and_paths_scope(call, workdir) -> None:
    one = view(call("render_view", paths=[str(workdir / "documents" / "part.txt")]))
    assert {e["document"] for e in one["edges"]} == {"part"}
    assert view(call("render_view", run_id="run-a"))["scope"]["runs_used"] == ["run-a"]
    assert "error" in call("render_view", run_id="nope")


# ------------------------------------------------------------------------------------------ R2
def test_assistant_slots_are_escaped_and_citations_checked(call) -> None:
    eid = call("list_edges", run_id="run-a")["items"][0]["edge_id"]
    q, ans = "<script>alert(1)</script>?", "A & B <img src=x onerror=alert(1)> </script><b>x</b>"
    r = call("render_view", question=q, answer=ans, cited_edge_ids=[eid, "ffffffffff", f"run-a/{eid}"])
    page = page_of(r)
    for raw in ("<script>alert(1)", "<img src=x", "</script><b>"):
        assert raw not in page, raw
    assert_self_contained(page)
    d = view(r)
    assert d["assistant"]["question"] == q and d["assistant"]["answer"] == ans   # kept as text, shown as text
    assert r["unverified_citations"] == ["ffffffffff"] and "ffffffffff" in r["_text"]
    st = {c["id"]: c["status"] for c in r["citations"]}
    assert st == {eid: "verified", "ffffffffff": "unverified citation", f"run-a/{eid}": "verified"}
    assert d["assistant"]["citations"] == r["citations"]
    # assistant text sits only in its own slot of the data, never in a server-filled field
    assert "alert(1)" not in json.dumps({k: v for k, v in d.items() if k != "assistant"})


# ------------------------------------------------------------------------------------------ R3
def write_key(workdir: Path, items, folder: str = "keys") -> str:
    d = workdir / folder
    d.mkdir(exist_ok=True)
    (d / "key.json").write_text(json.dumps(items), encoding="utf-8")
    return str(d / "key.json")


def test_compare_to_key(call, workdir) -> None:
    key = write_key(workdir, [
        {"subject": "brindlewave  SYSTEMS", "relationship": "acquired", "object": "Quillmoor Analytics"},
        {"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Harrowgate"},
        {"subject": "Velloran Freight Software", "relationship": "offers", "object": "RouteLedger",
         "source_file": "acq.txt"},
        {"subject": "Velloran Freight Software", "relationship": "offers", "object": "RouteLedger",
         "object_type": "COMMERCIAL_OFFERING", "sentence": "shown only"}])
    r = call("compare_to_key", key=key)
    assert r["counts"] == {"key_facts": 4, "asserted": 4, "not_asserted": 0, "left_out": 0, "found": 2, "missed": 2,
                           "false_positive": 0, "correctly_refused": 0, "edges": 5, "not_in_key": 3,
                           "found_by_engine": 2, "found_only_by_assistant": 0, "false_positive_by_engine": 0,
                           "false_positive_only_by_assistant": 0}
    assert [f["index"] for f in r["found"]] == [0, 3] and [m["index"] for m in r["missed"]] == [1, 2]
    assert "not a claim that it is wrong" in r["note"] and Path(r["saved"]).is_file()
    d = view(call("render_view"))                        # the last key is shown without passing it again
    assert d["key"]["counts"]["found"] == 2 and len(d["key"]["not_in_key"]) == 3
    assert sum(1 for e in d["edges"] if e["key_status"] == "not in the key") == 3


TWO_LISTS = [
    {"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics"},      # found
    {"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Harrowgate"},               # missed
    # not asserted, the object worded otherwise: matched by the same sentence (whitespace differs, key is a part)
    {"subject": "Brindlewave Systems", "relationship": "offers", "object": "its scheduling line",
     "status": "not_asserted", "reason": "plan", "source_file": "acq.txt",
     "sentence": "Brindlewave   Systems offers\nHarrowgate."},
    # the same, but another file: refused
    {"subject": "Brindlewave Systems", "relationship": "offers", "object": "its scheduling line",
     "status": "not_asserted", "reason": "plan", "source_file": "part.txt",
     "sentence": "Brindlewave Systems offers Harrowgate."},
    # same sentence, another subject: refused (the subject still matches by name)
    {"subject": "Quillmoor Analytics", "relationship": "acquired", "object": "the March deal",
     "status": "not_asserted", "reason": "rumour", "sentence": "Brindlewave Systems acquired Quillmoor Analytics"},
    # not asserted, matched by name: a false positive
    {"subject": "Velloran Freight Software", "relationship": "offers", "object": "RouteLedger",
     "status": "not_asserted", "reason": "called off"}]


def test_key_five_outcomes(call, workdir) -> None:
    r = call("compare_to_key", key=write_key(workdir, TWO_LISTS))
    c = r["counts"]
    assert (c["asserted"], c["not_asserted"]) == (2, 4)
    assert (c["found"], c["missed"], c["false_positive"], c["correctly_refused"], c["not_in_key"]) == (1, 1, 2, 2, 2)
    assert (c["false_positive_by_engine"], c["false_positive_only_by_assistant"]) == (2, 0)
    assert [x["index"] for x in r["found"]] == [0] and [x["index"] for x in r["missed"]] == [1]
    assert [x["index"] for x in r["false_positive"]] == [2, 5]
    assert [x["index"] for x in r["correctly_refused"]] == [3, 4]
    assert r["false_positive"][0]["edge_sentences"] == ["Brindlewave Systems offers Harrowgate."]
    assert r["false_positive"][1]["fact"]["reason"] == "called off"
    d = view(call("render_view"))
    assert dict(d["summary"])["refused correctly"] == "2 of 4"
    st = [e["key_status"] for e in d["edges"]]
    assert (st.count("found"), st.count("false positive"), st.count("not in the key")) == (1, 2, 2)
    for word in ("False positives", "Correctly refused", "Missed (false negatives)", "'reason'", "Not in key ("):
        assert word in JS, word


def test_no_refused_line_without_not_asserted_entries(call, workdir) -> None:
    call("compare_to_key", key=write_key(workdir, TWO_LISTS[:2]))
    assert "refused correctly" not in dict(view(call("render_view"))["summary"])


ACME = "Acme denied reports that it acquired the sensing unit, though Acme acquired Beta in 2024."
ACME_DOC = "Acme makes sensors. " + ACME + " Acme is based in Leeds."


def acme_edge(obj: str, quote: str, with_span: bool = True) -> dict:
    at = ACME_DOC.index(quote)
    return {"uid": f"r/{obj}", "subject": "Acme", "subject_type": "COMPANY", "relationship": "acquired",
            "object": obj, "object_type": "COMPANY", "source_file": "/d/a.txt", "sentence": quote, "kind": "llm",
            "char_start": at if with_span else None, "char_end": at + len(quote) if with_span else None}


def acme_key(*asserted: dict) -> list[dict]:
    from kgspin_mcp.keycheck import load_key
    return load_key(json.dumps([{"subject": "Acme", "relationship": "acquired", "object": "the sensing unit",
                                 "status": "not_asserted", "reason": "denied", "source_file": "a.txt",
                                 "sentence": ACME}, *asserted]))


def outcome(facts: list[dict], edge: dict) -> str:
    from kgspin_mcp.keycheck import compare, edge_status
    return edge_status(compare(facts, [edge], lambda e: False, lambda p: ACME_DOC))[edge["uid"]]


def test_a_true_fact_from_the_denial_sentence_is_not_a_false_positive() -> None:
    beta = {"subject": "Acme", "relationship": "acquired", "object": "Beta", "source_file": "a.txt"}
    # a short quote of a true fact inside the long key sentence, no span: not matched
    assert outcome(acme_key(), acme_edge("Beta", "Acme acquired Beta", with_span=False)) == "not in the key"
    # with a span inside the key sentence, the asserted entry for the same fact keeps it out of the false positives
    assert outcome(acme_key(beta), acme_edge("Beta", "Acme acquired Beta")) == "found"


def test_the_denied_fact_is_a_false_positive_however_the_object_is_named() -> None:
    assert outcome(acme_key(), acme_edge("the sensing unit", "it acquired the sensing unit")) == "false positive"
    assert outcome(acme_key(), acme_edge("Acme Sensing", ACME)) == "false positive"          # same span, other name
    assert outcome(acme_key(), acme_edge("Acme Sensing", ACME, with_span=False)) == "false positive"  # key in edge
    # an edge from another sentence of the same document is not matched by the sentence rule
    assert outcome(acme_key(), acme_edge("Leeds", "Acme is based in Leeds")) == "not in the key"


def test_sentence_rule_details() -> None:
    from kgspin_mcp.keycheck import contains_sentence, load_key, matches, sentence_spans
    assert contains_sentence("x a b c y", "a  b\tc") and not contains_sentence("a b", "x a b c y")
    assert sentence_spans("one  two\nthree four", "two three") == [(5, 14)]
    edge = {"relationship": "divested", "subject": "Pennick and Rowe Controls", "subject_type": "COMPANY",
            "object": "Ardleigh Sensor Group", "object_type": "COMPANY", "source_file": "/d/denial.txt",
            "sentence": "Pennick and Rowe Controls on Wednesday denied that it would sell its sensing division."}
    (fact,) = load_key(json.dumps([{"subject": "pennick and rowe controls", "relationship": "divested",
                                    "object": "sensing division", "status": "not_asserted", "reason": "denied",
                                    "source_file": "denial.txt",
                                    "sentence": "denied that it would sell its sensing division"}]))
    assert matches(fact, edge, False)
    assert not matches({**fact, "status": "asserted"}, edge, False)      # asserted entries never match by sentence
    assert not matches({**fact, "subject": "Ardleigh Sensor Group"}, edge, False)       # subject still by name
    rival = {**fact, "relationship": "competes_with"}                    # undirected: either direction
    swapped = {**edge, "relationship": "competes_with", "subject": edge["object"], "object": edge["subject"]}
    assert matches(rival, swapped, True) and not matches(rival, swapped, False)


@pytest.mark.parametrize("item,msg", [
    ({"status": "not_asserted"}, "needs a short reason"),
    ({"status": "not_asserted", "reason": "  "}, "needs a short reason"),
    ({"status": "maybe", "reason": "x"}, "status must be one of"),
    ({"status": "not_asserted", "reason": "denied", "why": "x"}, "unknown field")])
def test_status_and_reason_are_checked(call, workdir, item, msg) -> None:
    base = {"subject": "a", "relationship": "acquired", "object": "b"}
    assert msg in call("compare_to_key", key=write_key(workdir, [{**base, **item}]))["error"]


def test_key_direction_follows_the_bundle(call, state, workdir) -> None:
    m = json.loads((state.store.dir("run-a") / "run.json").read_text())
    m["bundle"] = str(bp.example_bundle("financial"))   # competes_with is undirected there, acquired directed
    m["bundle_sha256"] = hashlib.sha256(bp.example_bundle("financial").read_bytes()).hexdigest()
    state.policy.out.write_signed(state.store.dir("run-a") / "run.json", json.dumps(m).encode())
    key = write_key(workdir, [
        {"subject": "Brindlewave Systems", "relationship": "competes_with", "object": "Quillmoor Analytics"},
        {"subject": "Quillmoor Analytics", "relationship": "acquired", "object": "Brindlewave Systems"}])
    r = call("compare_to_key", key=key)
    assert [f["index"] for f in r["found"]] == [0] and [x["index"] for x in r["missed"]] == [1]


@pytest.mark.parametrize("folder", ["gold", "my-holdout", ".hidden", "sealed-set"])
def test_key_in_held_back_folder_is_refused(call, workdir, folder) -> None:
    key = write_key(workdir, [{"subject": "a", "relationship": "b", "object": "c"}], folder)
    r = call("compare_to_key", key=key)
    assert "error" in r and "treated as answer data, never read as source documents" in r["error"]


@pytest.mark.parametrize("items,msg", [({"subject": "a"}, "JSON list"), ([{"subject": "a"}], "relationship"),
                                       ([{"subject": "a", "relationship": "r", "object": "o", "x": 1}],
                                        "unknown field")])
def test_bad_key_is_explained(call, workdir, items, msg) -> None:
    assert msg in call("compare_to_key", key=write_key(workdir, items))["error"]


# ------------------------------------------------------------------------------------------ R4
def test_cost_and_network_facts_are_derived() -> None:
    from kgspin_mcp import runs as R
    base = {"OPENROUTER_API_KEY": "placeholder", "PATH": "/bin"}
    env = R.engine_env(base, (), False)
    assert "OPENROUTER_API_KEY" not in env and env["HF_HUB_OFFLINE"] == "1"
    f = R.cost_and_network("deterministic", env, ())
    assert (f["llm_calls"], f["api_key_used"], f["engine_network"]) == (0, False, R.OFFLINE_TEXT)
    assert R.OFFLINE_TEXT == "offline switches set (not enforced)"
    f = R.cost_and_network("deterministic", R.engine_env(base, (), True), ())
    assert f["engine_network"] == "model download allowed" and f["llm_calls"] == 0
    env = R.engine_env(base, ("OPENROUTER_API_KEY",), False)
    assert env["OPENROUTER_API_KEY"] == "placeholder"
    f = R.cost_and_network("llm", env, ("OPENROUTER_API_KEY",), "openrouter")
    assert f["llm_calls"] is None and f["api_key_used"] is None and f["api_key_available_to_engine"] is True
    assert "placeholder" not in json.dumps(f)            # names only, never a value


def test_extract_and_check_record_the_facts(state, workdir, fake_runner, monkeypatch) -> None:
    from kgspin_mcp import catalog as C

    from .test_server import ready
    monkeypatch.setattr(C, "pipeline_status", ready)
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    r = call("extract", paths=["documents"], bundle="financial", pipeline="discovery_deep", wait_seconds=60)
    f = r["cost_and_network"]
    assert (f["llm_calls"], f["api_key_used"], f["engine_network"]) == (0, False, "offline switches set (not enforced)")
    d = call("check_determinism", paths=["documents"], bundle="financial")
    assert d["identical"] and Path(d["saved"]).is_file()
    v = view(call("render_view", run_id=d["run_2"]["run_id"]))
    assert v["runs"][0]["determinism"]["identical"] is True
    assert v["runs"][0]["determinism"]["run_1"]["run_content_sha256"] == d["run_1"]["run_content_sha256"]
    assert v["runs"][0]["cost_and_network"]["llm_calls"] == 0
    sm = dict(v["summary"])
    assert sm["same result twice"].startswith("yes: the determinism check's two repeat runs of this request")
    assert sm["LLM calls by the engine"] == "0"


def test_check_states_what_quote_checked_means(call) -> None:
    doc = "documents/brindlewave-acquisition.txt"
    r = call("check_proposals", path=doc, bundle="financial", entities=[
        {"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems announced"},
        {"name": "Quillmoor Analytics", "type": "COMPANY", "quote": "acquired Quillmoor Analytics"}],
        relationships=[
        {"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics",
         "subject_type": "COMPANY", "object_type": "COMPANY",
         "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"}])
    assert "does NOT mean the sentence asserts the fact" in r["quote_checked_means"]
    acc = r["relationships"]["quote_checked"][0]
    assert acc["definition"] and acc["sentence"].startswith("Brindlewave Systems announced")
    assert r["cost_and_network"]["engine_process"] is False and "llm_calls" not in r["cost_and_network"]
    v = view(call("render_view"))
    assert "does NOT mean the sentence asserts the fact" in v["quote_checked_means"] and v["definitions"]["acquired"]
    assert v["proposals"][0]["quote_checked"][0]["sentence"].startswith("Brindlewave Systems announced")
    assert sum(1 for e in v["edges"] if e["kind"] == "assistant-proposed") == 1


# ------------------------------------------------------------------------------------------ side by side
def test_side_by_side(call, state, workdir) -> None:
    out = acq_output()
    out["relationships"] = out["relationships"][:1]
    make_run(state, workdir, "run-b", {"acq": (ACQ, out), "part": (PART, part_output())})
    r = call("render_view", compare_runs=["run-a", "run-b"])
    assert "error" not in r, r
    d = view(r)
    assert d["side_by_side"]["runs"] == ["run-a", "run-b"] and d["counts"]["edges"] == 8
    assert d["side_by_side"]["facts_by_runs"] == {"all runs": 3, "only run-a": 2}
    assert {e["runset"] for e in d["edges"]} == {"all runs", "only run-a"}
    assert call("render_view", compare_runs=["run-a", "run-b"])["view_sha256"] == r["view_sha256"]
    assert_self_contained(page_of(r))
    assert d["colours"]["line_field"] == "runset"
    key = write_key(workdir, TWO_LISTS)
    per_run = view(call("render_view", compare_runs=["run-a", "run-b"], key=key))["key_by_run"]
    assert set(per_run) == {"run-a", "run-b"}
    for counts in per_run.values():
        assert {"found", "missed", "false_positive", "correctly_refused", "not_in_key"} <= set(counts)
    assert (per_run["run-a"]["false_positive"], per_run["run-b"]["false_positive"]) == (2, 1)


def test_side_by_side_compares_the_documents_the_runs_share(call, state, workdir) -> None:
    """One rule: compare_runs compares the documents every run has a graph of (same file, same content), and says
    which documents were compared and which were left out; runs that share none are refused with what to do."""
    make_run(state, workdir, "run-c", {"acq": (ACQ, acq_output())})       # one of run-a's two documents
    r = call("render_view", compare_runs=["run-a", "run-c"])
    assert "error" not in r, r
    sb = r["side_by_side"]["documents"]
    assert sb["compared"] == ["acq.txt"] and sb["left_out"] == [{"run_id": "run-a", "document": "part.txt"}]
    assert "Side by side on acq.txt; left out: part.txt (run-a)" in r["_text"]
    d = view(r)
    assert d["side_by_side"]["documents"] == sb and {x["label"] for x in d["documents"]} == {"acq"}
    assert {e["document"] for e in d["edges"]} == {"acq"}
    assert d["side_by_side"]["facts_by_runs"] == {"all runs": 3}
    assert "Documents compared: " in JS and "Left out (not in every run): " in JS
    # nothing shared: refused, with what to do
    (workdir / "documents" / "other.txt").write_text(PART, encoding="utf-8")
    make_run(state, workdir, "run-d", {"other": (PART, part_output())})
    err = call("render_view", compare_runs=["run-c", "run-d"])["error"]
    assert "share no document" in err and "acq.txt" in err and "other.txt" in err and "same file" in err
    assert "two or three" in call("render_view", compare_runs=["run-a"])["error"]


def test_compare_to_key_scores_only_the_documents_compared(call, workdir) -> None:
    """compare_to_key with paths (or run_id) scores only the key entries of the documents compared: an entry for
    another document is left out, never counted as missed; an entry with no source_file is scored."""
    key = write_key(workdir, [
        {"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics",
         "source_file": "acq.txt"},
        {"subject": "Velloran Freight Software", "relationship": "offers", "object": "RouteLedger",
         "source_file": "part.txt"},
        {"subject": "Velloran Freight Software", "relationship": "acquired", "object": "Nobody Ltd",
         "source_file": "part.txt"},
        {"subject": "Brindlewave Systems", "relationship": "offers", "object": "Nothing Here"}])
    whole = call("compare_to_key", key=key)
    assert (whole["counts"]["found"], whole["counts"]["missed"], whole["counts"]["left_out"]) == (2, 2, 0)
    one = call("compare_to_key", key=key, paths=[str(workdir / "documents" / "acq.txt")])
    assert one["counts"]["key_facts"] == 2 and one["counts"]["left_out"] == 2
    assert (one["counts"]["found"], one["counts"]["missed"]) == (1, 1)
    assert [m["index"] for m in one["missed"]] == [3] and [x["index"] for x in one["left_out"]] == [1, 2]


# ------------------------------------------------------------------------------------------ Mermaid and export
def test_mermaid_and_export(call) -> None:
    r = call("render_view", mermaid=True)
    assert r["mermaid"].startswith("flowchart LR\n") and r["mermaid"].count("-->") == 5
    assert call("render_view", mermaid=True)["mermaid"] == r["mermaid"]
    x = call("export_graph")
    root = ET.parse(x["graphml"]).getroot()
    ns = {"g": "http://graphml.graphdrawing.org/xmlns"}
    assert len(root.findall(".//g:edge", ns)) == 5 == x["edges"]
    rows = list(csv.DictReader(io.StringIO(Path(x["csv"]).read_text(encoding="utf-8"))))
    assert len(rows) == 5 and all(r["sentence"] and r["char_start"] for r in rows)


# ------------------------------------------------------------------------------------------ sizes
def synthetic(n_edges: int) -> tuple[str, dict]:
    """Companies linked by four relationships; every offers edge goes to its own product (a leaf)."""
    rels = ("acquired", "competes_with", "offers", "is_subsidiary_of")
    names = [f"Company {chr(65 + i % 26)}{i // 26}" for i in range(max(4, n_edges // 3 + 3))]
    sents, ents, edges, pos = [], {}, [], 0
    for i in range(n_edges):
        p = rels[i % len(rels)]
        s, o = names[i % len(names)], names[(i * 7 + 3) % len(names)]
        o = f"Product {i}" if p == "offers" else (names[(i + 1) % len(names)] if s == o else o)
        sent = f"{s} {p.replace('_', ' ')} {o} in case {i}."
        for nm, off in ((s, 0), (o, sent.index(o, len(s)))):
            typ = "COMMERCIAL_OFFERING" if nm.startswith("Product") else "COMPANY"
            ents.setdefault(nm, {"surface": nm, "object_id": "d:" + nm.lower(), "verdict": "typed:" + typ,
                                 "span": [pos + off, pos + off + len(nm)]})
        edges.append({"subject": "d:" + s.lower(), "predicate": p, "object": "d:" + o.lower(), "confidence": 0.9,
                      "evidence": sent, "evidence_offsets": {"char_start": pos, "char_end": pos + len(sent)}})
        sents.append(sent)
        pos += len(sent) + 1
    return " ".join(sents), {"flow": "discovery_deep", "admitted_entities": list(ents.values()),
                             "relationships": edges}


def sized(state, workdir, n: int):
    text, out = synthetic(n)
    make_run(state, workdir, f"size-{n}", {f"s{n}": (text, out)})
    m = json.loads((state.store.dir(f"size-{n}") / "run.json").read_text())
    m["bundle"] = str(bp.example_bundle("financial"))   # competes_with is undirected there
    m["bundle_sha256"] = hashlib.sha256(bp.example_bundle("financial").read_bytes()).hexdigest()
    state.policy.out.write_signed(state.store.dir(f"size-{n}") / "run.json", json.dumps(m).encode())
    mcp = build_server(state)
    return lambda: structured(asyncio.run(mcp.call_tool("render_view", {"run_id": f"size-{n}", "mermaid": True})))


@pytest.mark.parametrize("n", [15, 50, 200])
def test_sizes(state, workdir, n) -> None:
    render = sized(state, workdir, n)
    r = render()
    page = page_of(r)
    d = view(r)
    assert d["counts"]["edges"] == n and len({e["uid"] for e in d["edges"]}) == n
    assert_self_contained(page)
    assert d["layout"]["leaves_shown"] == (n <= V.LEAVES_SHOWN_MAX_EDGES) and d["layout"]["leaves"] > 0
    assert all(e["directed"] == (e["relationship"] != "competes_with") for e in d["edges"])
    assert all(e["to_leaf"] == (e["relationship"] == "offers") for e in d["edges"])
    assert all(e["path"] and e["path_compact"] is None for e in d["edges"] if e["to_leaf"])
    assert (r["mermaid"].startswith("flowchart")) == (n <= V.MERMAID_MAX_EDGES)
    f = state.store.dir(f"size-{n}") / "graphs" / f"s{n}-graph.json"
    g = G.loads(f.read_bytes(), f.name)
    assert len(g["edges"]) == n
    again = render()
    assert page_of(again) == page and again["view_sha256"] == r["view_sha256"]


def overlaps(boxes: list[list[float]]) -> list[tuple]:
    out = []
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            if a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]:
                out.append((a, b))
    return out


@pytest.mark.parametrize("n", [15, 50])
def test_node_label_boxes_do_not_overlap(state, workdir, n) -> None:
    d = view(sized(state, workdir, n)())
    full = [[float(x) for x in nd["box"]] for nd in d["nodes"]]
    compact = [[float(x) for x in nd["box_compact"]] for nd in d["nodes"] if not nd.get("leaf_of")]
    assert not overlaps(full) and not overlaps(compact)
    for boxes, size in ((full, d["layout"]["size"]), (compact, d["layout"]["size_compact"])):
        w, h = (float(x) for x in size)
        assert all(b[0] >= 0 and b[1] >= 0 and b[0] + b[2] <= w and b[1] + b[3] <= h for b in boxes)


@pytest.mark.parametrize("n", [15, 30, 50])
def test_narrow_placement_wraps_layers_without_shrinking(state, workdir, n) -> None:
    from kgspin_mcp import view as V
    d = view(sized(state, workdir, n)())
    if n > V.DOWN_MAX_EDGES:                         # larger graphs scroll sideways; no narrow placement is sent
        assert "size_down" not in d["layout"] and all("box_down" not in nd for nd in d["nodes"])
        return
    full = [[float(x) for x in nd["box_down"]] for nd in d["nodes"]]
    compact = [[float(x) for x in nd["box_down_compact"]] for nd in d["nodes"] if not nd.get("leaf_of")]
    assert not overlaps(full) and not overlaps(compact)
    for boxes, size in ((full, d["layout"]["size_down"]), (compact, d["layout"]["size_down_compact"])):
        w, h = (float(x) for x in size)
        assert w <= V.DOWN_WIDTH + 30                  # rows wrap at DOWN_WIDTH (+ room for the right-hand curves)
        assert all(b[0] >= 0 and b[1] >= 0 and b[0] + b[2] <= w and b[1] + b[3] <= h for b in boxes)
    assert all(e["path_down"] for e in d["edges"])
    # same layers, top to bottom: a node's column never sits above an earlier column's top row
    by_col: dict = {}
    for nd in d["nodes"]:
        if not nd.get("leaf_of"):
            by_col.setdefault(nd["column"], []).append(float(nd["box_down"][1]))
    cols = sorted(by_col)
    assert all(max(by_col[a]) < min(by_col[b]) for a, b in zip(cols, cols[1:], strict=False))


def test_page_never_shrinks_the_picture_and_keeps_fine_print_one_click_away() -> None:
    from kgspin_mcp import shell as UI
    js, css = UI.JS, UI.CSS
    assert "FIT_MIN_SCALE" not in js and "svg.setAttribute('width',size[0])" in js
    assert "'_down'" in js and "more('how this is computed'" in js and "more('how a key entry is matched'" in js
    assert "Quote checked = the quote is in the document, names both, and the schema allows the pair of types." in js
    assert "OUTCOME_OPEN={missed:true,false_positive:true}" in js
    assert "@media (max-width:800px)" in css and "table.cards" in css
    assert ".node.leaf text{font-size:12px}" in css and ".elabel{display:none;font-size:12px" in css
    order = [js.index(s) for s in ("root.appendChild(graph(D))", "root.appendChild(key(D))",
                                   "root.appendChild(proposals(D))", "root.appendChild(edgeTable(D))",
                                   "root.appendChild(ran(D))")]
    assert order == sorted(order)
