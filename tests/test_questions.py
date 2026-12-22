"""The question tools (entity_neighbours, edges_between, find_edges) over hand-written run outputs, grouped by name
(the default) and strict (group_by_name=false).

Each run below is written the way a finished extraction leaves it: the engine's per-document output (in the shape
the engine's runner writes, reduced to the fields this server reads) turned into document graphs, plus run.json.
No engine and no model."""

from __future__ import annotations

import asyncio
import itertools
import json
import os
from pathlib import Path

import pytest

from kgspin_mcp import graph as G
from kgspin_mcp import questions as Q
from kgspin_mcp import runs as R
from kgspin_mcp.server import build_server

from .conftest import structured

ACQ_SENTENCES = ("Brindlewave Systems acquired Quillmoor Analytics in March.",
                 "Quillmoor Analytics competes with Brindlewave Systems in Europe.",
                 "Brindlewave Systems offers Harrowgate.")
ACQ = " ".join(ACQ_SENTENCES)
PART = "Velloran Freight Software competes with Brindlewave Systems. Velloran Freight Software offers RouteLedger."
# one document where the engine kept two identities named "Kestrel" (two sections)
TWO = "Kestrel is a robot. Ostley Industrial Group offers Kestrel.\n\nKestrel Ltd says Kestrel competes with Ostley."
# a third document naming two of ACQ's entities with other case and spacing
NOTE = "  BRINDLEWAVE  systems owns quillmoor analytics."
# two documents whose company names differ only by punctuation
ACME1, ACME2 = "Acme, Inc. supplies Brindlewave Systems.", "Acme Inc supplies Velloran Freight Software."


def ent(text: str, surface: str, type_: str, section: str = "default", nth: int = 0) -> dict:
    start = -1
    for _ in range(nth + 1):
        start = text.index(surface, start + 1)
    return {"surface": surface, "span": [start, start + len(surface)], "object_id": f"{section}:{surface.lower()}",
            "verdict": f"typed:{type_}"}


def rel(text: str, s: str, p: str, o: str, sentence: str) -> dict:
    start = text.index(sentence)
    return {"subject": s, "predicate": p, "object": o, "confidence": 0.9, "evidence": sentence,
            "evidence_offsets": {"char_start": start, "char_end": start + len(sentence), "surface_start": 0,
                                 "surface_end": len(sentence)},
            "producers": {"model_proposal": 0.9}, "evidence_source": "model_proposal"}


def acq_output() -> dict:
    s1, s2, s3 = ACQ_SENTENCES
    return {"flow": "discovery_deep", "flow_sha256": "f" * 16,
            "admitted_entities": [ent(ACQ, "Brindlewave Systems", "COMPANY"),
                                  ent(ACQ, "Quillmoor Analytics", "COMPANY"),
                                  ent(ACQ, "Harrowgate", "COMMERCIAL_OFFERING")],
            "relationships": [
                rel(ACQ, "default:brindlewave systems", "acquired", "default:quillmoor analytics", s1),
                rel(ACQ, "default:quillmoor analytics", "competes_with", "default:brindlewave systems", s2),
                rel(ACQ, "default:brindlewave systems", "offers", "default:harrowgate", s3)]}


def part_output() -> dict:
    a, b = PART.split(" Velloran")
    b = "Velloran" + b
    return {"flow": "discovery_deep", "flow_sha256": "f" * 16,
            "admitted_entities": [ent(PART, "Velloran Freight Software", "COMPANY"),
                                  ent(PART, "Brindlewave Systems", "COMPANY"),
                                  ent(PART, "RouteLedger", "COMMERCIAL_OFFERING")],
            "relationships": [
                rel(PART, "default:velloran freight software", "competes_with", "default:brindlewave systems", a),
                rel(PART, "default:velloran freight software", "offers", "default:routeledger", b)]}


def two_output() -> dict:
    a, b = "Ostley Industrial Group offers Kestrel.", "Kestrel Ltd says Kestrel competes with Ostley."
    return {"flow": "discovery_deep", "flow_sha256": "f" * 16,
            "admitted_entities": [ent(TWO, "Kestrel", "COMMERCIAL_OFFERING", "default"),
                                  ent(TWO, "Ostley Industrial Group", "COMPANY"),
                                  ent(TWO, "Kestrel", "COMPANY", "s2", nth=3),
                                  ent(TWO, "Ostley", "COMPANY", "s2", nth=1)],
            "relationships": [rel(TWO, "default:ostley industrial group", "offers", "default:kestrel", a),
                              rel(TWO, "s2:kestrel", "competes_with", "s2:ostley", b)]}


def note_output() -> dict:
    s = NOTE.strip()
    return {"flow": "discovery_deep", "flow_sha256": "f" * 16,
            "admitted_entities": [ent(NOTE, "BRINDLEWAVE  systems", "COMPANY"),
                                  ent(NOTE, "quillmoor analytics", "COMPANY")],
            "relationships": [rel(NOTE, "default:brindlewave  systems", "owns", "default:quillmoor analytics", s)]}


def supplies_output(text: str, a: str, b: str) -> dict:
    return {"flow": "discovery_deep", "flow_sha256": "f" * 16,
            "admitted_entities": [ent(text, a, "COMPANY"), ent(text, b, "COMPANY")],
            "relationships": [rel(text, f"default:{a.lower()}", "supplies", f"default:{b.lower()}", text)]}


CLOCK = itertools.count(1_000)


def make_run(state, workdir: Path, run_id: str, docs: dict[str, tuple[str, dict]], status: str = "complete",
             pid: int | None = None, doc_status: str = "ok", kind: str = "deterministic") -> None:
    """A run folder as extract leaves it; each call finishes later than the one before."""
    run_dir = state.store.dir(run_id)
    rows, by_label = [], {}
    for label, (text, output) in docs.items():
        path = workdir / "documents" / f"{label}.txt"
        path.write_text(text, encoding="utf-8")
        g = G.from_engine_output(output, label, path, text, kind)
        state.policy.out.write_signed(run_dir / "graphs" / f"{label}-graph.json", G.dumps(g))
        rows.append({"label": label, "path": str(path), "sha256": g["document"]["sha256"]})
        by_label[label] = {"status": doc_status}
    manifest = {"run_id": run_id, "kind": kind, "pipeline": "discovery_deep", "status": status,
                "pid": pid, "pid_started": R.process_started(pid) if pid else None, "finished": next(CLOCK),
                "documents": rows, "documents_by_label": by_label, "pending": []}
    state.policy.out.write_signed(run_dir / "run.json", json.dumps(manifest).encode())


@pytest.fixture
def call(state, workdir):
    make_run(state, workdir, "run-a", {"acq": (ACQ, acq_output()), "part": (PART, part_output())})
    mcp = build_server(state)

    def _call(tool: str, **args) -> dict:
        return structured(asyncio.run(mcp.call_tool(tool, args)))
    return _call


def member_ids(group: dict) -> list[str]:
    return [m["entity_id"] for m in group["members"]]


def doc(workdir: Path, label: str) -> str:
    return str(workdir / "documents" / f"{label}.txt")


# ------------------------------------------------------------------------------------------ the name key
def test_name_key_is_one_simple_rule() -> None:
    assert Q.name_key("  Brindlewave \t  SYSTEMS\n") == "brindlewave systems"
    assert Q.name_key("Ｂｒｉｎｄｌｅｗａｖｅ") == "brindlewave"              # NFKC: full-width letters
    assert Q.name_key("STRASSE") == Q.name_key("straße")                    # case folding, not lower()
    assert Q.name_key("Acme, Inc.") != Q.name_key("Acme Inc")               # punctuation is kept
    assert Q.name_key("Acme") != Q.name_key("Acme Inc.")                    # nothing partial


# ------------------------------------------------------------------------------------------ entity_neighbours
def test_neighbours_normal(call, workdir: Path) -> None:
    r = call("entity_neighbours", entity="quillmoor analytics")
    assert r["status"] == "ok" and r["grouped_by"] == "name" and "not entity resolution" in r["grouping_note"]
    assert r["entity"]["name"] == "Quillmoor Analytics" and r["entity"]["members_total"] == 1
    assert r["total"] == 2
    by_dir = {i["direction"]: i for i in r["items"]}
    assert by_dir["incoming"]["relationship"] == "acquired"
    assert by_dir["outgoing"]["relationship"] == "competes_with"
    for i in r["items"]:
        assert i["neighbour"]["name"] == "Brindlewave Systems" and i["neighbour"]["type"] == "COMPANY"
        assert i["run_id"] == "run-a" and i["source_file"] == doc(workdir, "acq")
        assert i["sentence"] in ACQ and i["confidence"] == 0.9   # the recorded sentence, verbatim
    assert [(n["name"], n["edges"]) for n in r["neighbours"]] == [("Brindlewave Systems", 2)]
    assert r["scope"] == {"runs_used": ["run-a"], "documents_read": 2}


def test_neighbours_no_match(call) -> None:
    assert call("entity_neighbours", entity="Brindlewave")["status"] == "no_match"   # whole names only


def test_same_name_other_case_and_spacing_is_one_group(call, state, workdir) -> None:
    make_run(state, workdir, "run-b", {"note": (NOTE, note_output())})
    r = call("entity_neighbours", entity=" brindlewave SYSTEMS ")
    assert r["status"] == "ok" and r["entity"]["type"] == "COMPANY"
    assert r["entity"]["name"] == "Brindlewave Systems"                    # the most frequent spelling
    assert r["entity"]["members_total"] == 3
    assert {(m["document"], m["name"]) for m in r["entity"]["members"]} == {
        ("acq", "Brindlewave Systems"), ("part", "Brindlewave Systems"), ("note", "BRINDLEWAVE  systems")}
    assert r["total"] == 5                                                  # 3 in acq, 1 in part, 1 in note
    for i in r["items"]:                                                    # each edge keeps its own document
        assert i["source_file"] == doc(workdir, i["document"]) and i["sentence"]
        assert i["run_id"] == ("run-b" if i["document"] == "note" else "run-a")
    assert {i["document"] for i in r["items"]} == {"acq", "part", "note"}
    quill = next(n for n in r["neighbours"] if n["name"] == "Quillmoor Analytics")
    assert quill["edges"] == 3 and quill["members_total"] == 2              # neighbours are grouped the same way
    assert {m["document"] for m in quill["members"]} == {"acq", "note"}


def test_same_name_two_types_is_not_grouped(call, state, workdir) -> None:
    make_run(state, workdir, "run-b", {"two": (TWO, two_output())})
    r = call("entity_neighbours", entity="KESTREL")
    assert r["status"] == "ambiguous" and r["candidates_total"] == 2 and "ask_the_user" in r
    assert {c["type"] for c in r["candidates"]} == {"COMPANY", "COMMERCIAL_OFFERING"}
    assert "different types" in r["note"]
    n = call("entity_neighbours", entity="Kestrel", type="COMPANY")
    assert n["status"] == "ok"
    assert [(i["relationship"], i["neighbour"]["name"]) for i in n["items"]] == [("competes_with", "Ostley")]


def test_entity_id_addresses_one_member_only(call) -> None:
    g = call("entity_neighbours", entity="Brindlewave Systems")
    assert g["status"] == "ok" and g["entity"]["members_total"] == 2 and g["total"] == 4
    pick = next(m for m in g["entity"]["members"] if m["document"] == "part")
    n = call("entity_neighbours", entity=pick["entity_id"])
    assert n["status"] == "ok" and n["entity"]["addressed_by"] == "entity_id"
    assert member_ids(n["entity"]) == [pick["entity_id"]] and n["total"] == 1
    assert n["items"][0]["neighbour"]["name"] == "Velloran Freight Software"


def test_neighbours_limit_and_total(call) -> None:
    r = call("entity_neighbours", entity="Brindlewave Systems", limit=1)
    assert (r["total"], r["returned"], r["next_offset"]) == (4, 1, 1)
    r = call("entity_neighbours", entity="Brindlewave Systems", relationship="offers")
    assert r["total"] == 1 and r["items"][0]["neighbour"]["name"] == "Harrowgate"


# ------------------------------------------------------------------------------------------ edges_between
def test_edges_between_both_directions(call) -> None:
    r = call("edges_between", entity_a="Brindlewave Systems", entity_b="Quillmoor Analytics")
    assert r["status"] == "ok" and r["total"] == 2 and r["grouped_by"] == "name"
    assert {(i["direction"], i["relationship"]) for i in r["items"]} == {("a_to_b", "acquired"),
                                                                       ("b_to_a", "competes_with")}
    assert all(i["sentence"] and i["source_file"].endswith("acq.txt") for i in r["items"])
    swapped = call("edges_between", entity_a="Quillmoor Analytics", entity_b="Brindlewave Systems")
    assert {(i["direction"], i["relationship"]) for i in swapped["items"]} == {("b_to_a", "acquired"),
                                                                               ("a_to_b", "competes_with")}
    one = call("edges_between", entity_a="Quillmoor Analytics", entity_b="Brindlewave Systems", limit=1)
    assert (one["total"], one["returned"]) == (2, 1)


def test_edges_between_across_documents(call, state, workdir) -> None:
    make_run(state, workdir, "run-b", {"note": (NOTE, note_output())})
    r = call("edges_between", entity_a="Brindlewave Systems", entity_b="Quillmoor Analytics")
    assert r["status"] == "ok" and r["total"] == 3
    assert sorted((i["document"], i["relationship"]) for i in r["items"]) == [
        ("acq", "acquired"), ("acq", "competes_with"), ("note", "owns")]
    owns = next(i for i in r["items"] if i["relationship"] == "owns")
    assert owns["direction"] == "a_to_b" and owns["sentence"] == NOTE.strip() and owns["run_id"] == "run-b"


def test_edges_between_no_match_ambiguous_and_other_document(call, state, workdir) -> None:
    r = call("edges_between", entity_a="Nobody", entity_b="Quillmoor Analytics")
    assert r["status"] == "no_match" and r["side"] == "entity_a"
    # Velloran is only in "part"; Quillmoor only in "acq": no document names both
    r = call("edges_between", entity_a="Velloran Freight Software", entity_b="Quillmoor Analytics")
    assert r["status"] == "ok" and r["total"] == 0 and "no document in scope names both" in r["note"]
    assert call("edges_between", entity_a="Harrowgate", entity_b="harrowgate")["status"] == "same_entity"
    make_run(state, workdir, "run-b", {"two": (TWO, two_output())})
    r = call("edges_between", entity_a="Ostley", entity_b="Kestrel")
    assert r["status"] == "ambiguous" and r["side"] == "entity_b"
    r = call("edges_between", entity_a="Ostley", entity_b="Kestrel", type_b="COMPANY")
    assert r["total"] == 1 and r["items"][0]["direction"] == "b_to_a"


# ------------------------------------------------------------------------------------------ find_edges
def test_find_edges(call) -> None:
    r = call("find_edges", relationship="competes_with")
    assert r["total"] == 2 and {i["document"] for i in r["items"]} == {"acq", "part"}
    for i in r["items"]:
        assert i["run_id"] == "run-a" and i["sentence"] and i["source_file"] and i["subject"]["entity_id"]
    r = call("find_edges", relationship="offers", object_type="COMMERCIAL_OFFERING",
             subject="velloran freight software")
    assert r["total"] == 1 and r["items"][0]["object"]["name"] == "RouteLedger"
    assert call("find_edges", relationship="offers", subject_type="COMMERCIAL_OFFERING")["total"] == 0
    r = call("find_edges", relationship="offers", limit=1)
    assert (r["total"], r["returned"], r["next_offset"]) == (2, 1, 1)


def test_find_edges_no_match(call) -> None:
    r = call("find_edges", relationship="merged_with")
    assert r["total"] == 0 and r["relationships_present"] == ["acquired", "competes_with", "offers"]
    r = call("find_edges", relationship="acquired", subject="Nobody")
    assert r["total"] == 0 and "relationships_present" not in r


def test_find_edges_name_filter_lists_groups(call) -> None:
    r = call("find_edges", relationship="competes_with", object="  BRINDLEWAVE systems")
    assert r["total"] == 2 and r["grouped_by"] == "name" and {i["document"] for i in r["items"]} == {"acq", "part"}
    [g] = r["object_groups"]
    assert (g["name"], g["type"], g["members_total"], g["edges"]) == ("Brindlewave Systems", "COMPANY", 2, 2)
    one = call("find_edges", relationship="competes_with", object=g["members"][0]["entity_id"])
    assert one["total"] == 1 and one["object_groups"][0]["members_total"] == 1


# ------------------------------------------------------------------------------------------ punctuation, strict mode
def test_names_differing_by_punctuation_are_not_grouped(call, state, workdir) -> None:
    make_run(state, workdir, "run-b", {"acme1": (ACME1, supplies_output(ACME1, "Acme, Inc.", "Brindlewave Systems")),
                                       "acme2": (ACME2, supplies_output(ACME2, "Acme Inc",
                                                                         "Velloran Freight Software"))})
    r = call("entity_neighbours", entity="Acme Inc")
    assert r["status"] == "ok" and r["entity"]["members_total"] == 1
    assert r["entity"]["members"][0]["document"] == "acme2"
    assert [n["name"] for n in r["neighbours"]] == ["Velloran Freight Software"]
    r = call("find_edges", relationship="supplies", subject="acme, inc.")
    assert r["total"] == 1 and r["items"][0]["document"] == "acme1"


def test_group_by_name_false_is_strict(call, state, workdir) -> None:
    r = call("entity_neighbours", entity="Brindlewave Systems", group_by_name=False)
    assert r["status"] == "ambiguous" and r["grouped_by"] == "none" and r["candidates_total"] == 2
    assert {c["members"][0]["document"] for c in r["candidates"]} == {"acq", "part"}
    assert all(c["members_total"] == 1 for c in r["candidates"])
    pick = next(c for c in r["candidates"] if c["members"][0]["document"] == "part")
    assert pick["edges"] == 1
    n = call("entity_neighbours", entity=pick["members"][0]["entity_id"], group_by_name=False)
    assert n["status"] == "ok" and n["total"] == 1
    r = call("edges_between", entity_a="Quillmoor Analytics", entity_b="Brindlewave Systems", group_by_name=False)
    assert r["status"] == "ambiguous" and r["side"] == "entity_b"
    make_run(state, workdir, "run-b", {"note": (NOTE, note_output())})
    r = call("find_edges", relationship="competes_with", object="Brindlewave Systems", group_by_name=False)
    assert r["total"] == 2 and len(r["object_groups"]) == 2 and "separate" in r["grouping_note"]
    assert {g["members"][0]["document"] for g in r["object_groups"]} == {"acq", "part"}
    r = call("entity_neighbours", entity="quillmoor analytics", group_by_name=False)
    assert r["status"] == "ambiguous" and r["candidates_total"] == 2       # acq and note: not grouped


# ------------------------------------------------------------------------------------------ other_candidates
def focal_ids(r: dict) -> set[str]:
    return {(i["subject"] if i["direction"] == "outgoing" else i["object"])["entity_id"] for i in r["items"]}


def test_other_candidates_hint_rules(call, state, workdir) -> None:
    merrow = "Merrow & Finch supplies Merrow and Finch."
    make_run(state, workdir, "run-b", {
        "two": (TWO, two_output()),
        "acme1": (ACME1, supplies_output(ACME1, "Acme, Inc.", "Brindlewave Systems")),
        "acme2": (ACME2, supplies_output(ACME2, "Acme Inc", "Velloran Freight Software")),
        "merrow": (merrow, supplies_output(merrow, "Merrow & Finch", "Merrow and Finch"))})
    r = call("entity_neighbours", entity="Ostley")                          # words begin the other's
    [o] = r["other_candidates"]
    assert (o["name"], o["why"], o["edges"]) == ("Ostley Industrial Group", "one name is the start of the other", 1)
    assert o["members"][0]["document"] == "two" and o["members"][0]["source_file"] == doc(workdir, "two")
    assert r["other_candidates_total"] == 1 and "hint only" in r["other_candidates_note"]
    assert not focal_ids(r) & {m["entity_id"] for m in o["members"]}      # the server merged nothing
    assert r["entity"]["members_total"] == 1 and r["total"] == 1
    r = call("entity_neighbours", entity="Kestrel", type="COMPANY")         # a type-split name
    [k] = r["other_candidates"]
    assert (k["name"], k["type"], k["why"]) == ("Kestrel", "COMMERCIAL_OFFERING", "same name, different type")
    assert not focal_ids(r) & {m["entity_id"] for m in k["members"]}
    r = call("entity_neighbours", entity="Acme Inc")                        # punctuation
    assert [(o["name"], o["why"]) for o in r["other_candidates"]] == [
        ("Acme, Inc.", "same name ignoring punctuation and &/and")]
    assert all(i["document"] == "acme2" for i in r["items"])
    r = call("entity_neighbours", entity="Merrow & Finch")                  # "&" read as "and"
    assert [(o["name"], o["why"]) for o in r["other_candidates"]] == [
        ("Merrow and Finch", "same name ignoring punctuation and &/and")]
    r = call("edges_between", entity_a="Ostley", entity_b="Kestrel", type_b="COMPANY")
    assert {(o["for"], o["name"]) for o in r["other_candidates"]} == {("entity_a", "Ostley Industrial Group"),
                                                                       ("entity_b", "Kestrel")}
    r = call("find_edges", relationship="offers", object="kestrel")         # any type matched: no type split
    assert r["other_candidates"] == [] and r["other_candidates_total"] == 0
    r = call("find_edges", relationship="competes_with", object="Ostley")
    assert [(o["for"], o["name"]) for o in r["other_candidates"]] == [("object", "Ostley Industrial Group")]
    r = call("entity_neighbours", entity="Ostley", group_by_name=False)    # strict: no hints
    assert r["other_candidates"] == [] and r["other_candidates_total"] == 0
    pick = call("entity_neighbours", entity="Ostley")["entity"]["members"][0]["entity_id"]
    assert "other_candidates" not in call("entity_neighbours", entity=pick)  # an entity_id is not a name group


def test_other_candidates_are_bounded(call, state, workdir) -> None:
    names = [f"Zed {i}" for i in range(1, 13)]
    text = "Zed works. " + " ".join(f"{n} works." for n in names)
    out = {"flow": "discovery_deep", "flow_sha256": "f" * 16,
           "admitted_entities": [ent(text, "Zed", "COMPANY")] + [ent(text, n, "COMPANY") for n in names],
           "relationships": []}
    make_run(state, workdir, "run-z", {"zed": (text, out)})
    r = call("entity_neighbours", entity="Zed")
    assert r["other_candidates_total"] == 12 and len(r["other_candidates"]) == Q.MAX_OTHER == 10
    assert {o["why"] for o in r["other_candidates"]} == {"one name is the start of the other"}
    assert r["total"] == 0


# ------------------------------------------------------------------------------------------ runs and scope
def test_repeat_runs_do_not_double_edges(call, state, workdir) -> None:
    make_run(state, workdir, "run-a-repeat1", {"acq": (ACQ, acq_output()), "part": (PART, part_output())})
    make_run(state, workdir, "run-a-repeat2", {"acq": (ACQ, acq_output())})
    r = call("find_edges", relationship="competes_with")
    assert r["total"] == 2                                                  # not 6
    assert {(i["document"], i["run_id"]) for i in r["items"]} == {("acq", "run-a-repeat2"),
                                                                   ("part", "run-a-repeat1")}
    sc = r["scope"]
    assert sorted(sc["runs_used"]) == ["run-a-repeat1", "run-a-repeat2"] and sc["documents_read"] == 2
    sup = {s["run_id"]: s for s in sc["runs_superseded"]}
    assert sorted(sup["run-a"]["documents"]) == ["acq", "part"]
    assert sup["run-a"]["superseded_by"] == ["run-a-repeat1", "run-a-repeat2"]
    assert sup["run-a-repeat1"]["documents"] == ["acq"]
    n = call("entity_neighbours", entity="Brindlewave Systems")
    assert n["total"] == 4 and n["entity"]["members_total"] == 2
    only = call("find_edges", relationship="competes_with", run_id="run-a")
    assert only["total"] == 2 and only["scope"]["runs_used"] == ["run-a"] and "runs_superseded" not in only["scope"]


def test_assistant_check_does_not_supersede_engine_output(call, state, workdir) -> None:
    proposed = acq_output()
    proposed["admitted_entities"] = proposed["admitted_entities"][:2]
    proposed["relationships"] = proposed["relationships"][:1]           # repeats the engine's "acquired" edge
    make_run(state, workdir, "run-p", {"acq": (ACQ, proposed)}, kind="assistant-proposed")
    r = call("find_edges", relationship="acquired")
    assert r["total"] == 2                                                  # both kept, not deduplicated
    kinds = {i["run_id"]: i["result_kind"] for i in r["items"]}
    assert kinds["run-a"] == G.KIND_LABELS["deterministic"]
    assert kinds["run-p"] == G.KIND_LABELS["assistant-proposed"]
    assert r["items"][0]["sentence"] == r["items"][1]["sentence"]
    assert sorted(r["scope"]["runs_used"]) == ["run-a", "run-p"] and "runs_superseded" not in r["scope"]
    n = call("entity_neighbours", entity="Brindlewave Systems")
    assert n["total"] == 5                                                  # all 4 engine edges + the proposed one
    make_run(state, workdir, "run-a2", {"acq": (ACQ, acq_output())})       # a newer engine run of the same file
    r = call("find_edges", relationship="acquired")
    assert {i["run_id"] for i in r["items"]} == {"run-a2", "run-p"}
    [sup] = r["scope"]["runs_superseded"]
    assert sup == {"run_id": "run-a", "documents": ["acq"], "superseded_by": ["run-a2"]}
    assert "each result kind" in r["scope"]["rule"]


def test_scope_runs_skipped_and_run_filter(call, state, workdir) -> None:
    make_run(state, workdir, "run-live", {"live": (ACQ, acq_output())}, status="running", pid=os.getpid())
    old = state.store.dir("run-old")
    state.policy.out.write_signed(old / "graphs" / "x-graph.json",
                                  json.dumps({"format": "kgspin-mcp-graph/1"}).encode())
    state.policy.out.write_signed(old / "run.json", json.dumps({
        "run_id": "run-old", "kind": "deterministic", "status": "complete",
        "documents": [{"label": "x", "path": str(workdir / "x.txt"), "sha256": "0" * 64}],
        "documents_by_label": {}}).encode())
    r = call("find_edges", relationship="acquired")
    assert r["total"] == 1                                        # the running run's copy is not read
    skipped = {s["run_id"]: s["why"] for s in r["scope"]["runs_skipped"]}
    assert skipped["run-live"] == "still running" and "kgspin-mcp-graph/2" in skipped["run-old"]
    make_run(state, workdir, "run-c", {"acq": (ACQ, acq_output())}, doc_status="degraded")
    # a newer degraded run of the same file does not replace the good one
    r = call("entity_neighbours", entity="Quillmoor Analytics")
    assert r["status"] == "ok" and {i["run_id"] for i in r["items"]} == {"run-a"}
    assert not any(i.get("document_degraded") for i in r["items"])
    assert {s["run_id"] for s in r["scope"]["runs_superseded"]} >= {"run-c"}
    # read alone, it is marked plainly
    r = call("entity_neighbours", entity="Quillmoor Analytics", run_id="run-c")
    assert r["status"] == "ok" and all(i["document_degraded"] for i in r["items"])
    assert r["scope"]["degraded_documents"][0]["why"].startswith("degraded: a model did not load")
    assert "error" in call("find_edges", relationship="acquired", run_id="../x")


def test_server_info_lists_the_tools(call) -> None:
    info = call("server_info")
    assert {"entity_neighbours", "edges_between", "find_edges", "list_edges", "server_info"} <= set(info["tools"])
    assert info["questions"]["group_by_name_default"] is True and "NFKC" in info["questions"]["name_rule"]


def test_graph_edges_name_their_entities() -> None:
    g = G.from_engine_output(two_output(), "two", Path("/x/two.txt"), TWO, "deterministic")
    by_id = {e["id"]: e for e in g["entities"]}
    assert len(by_id) == 4                                  # two "Kestrel" identities stay two
    for e in g["edges"]:
        assert by_id[e["subject_id"]]["name"] == e["subject"] and by_id[e["object_id"]]["name"] == e["object"]
    kestrels = {by_id[e["object_id"]]["engine_id"] for e in g["edges"] if e["object"] == "Kestrel"}
    assert kestrels == {"default:kestrel"}
