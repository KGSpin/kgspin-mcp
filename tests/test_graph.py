from __future__ import annotations

from pathlib import Path

from kgspin_mcp import graph as G

TEXT = "Acme Widgets competes with Borel Tools. Borel Tools offers the Gauge line.\n"


def engine_output(confidence: float = 0.9) -> dict:
    return {"flow": "discovery_deep", "flow_sha256": "abc",
            "admitted_entities": [
                {"surface": "Acme Widgets", "object_id": "d:acme widgets", "verdict": "typed:COMPANY", "span": [0, 12]},
                {"surface": "Borel Tools", "object_id": "d:borel tools", "verdict": "typed:COMPANY", "span": [27, 38]},
                {"surface": "Gauge", "object_id": "d:gauge", "verdict": "typed:COMMERCIAL_OFFERING",
                 "span": [63, 68]}],
            "relationships": [
                {"subject": "d:acme widgets", "predicate": "competes_with", "object": "d:borel tools",
                 "confidence": confidence, "evidence": "Acme Widgets competes with Borel Tools.",
                 "evidence_offsets": {"char_start": 0, "char_end": 39, "surface_start": 0, "surface_end": 38},
                 "producers": {"model_proposal": confidence}, "evidence_source": "model_proposal"},
                {"subject": "d:borel tools", "predicate": "offers", "object": "d:gauge", "confidence": 0.5,
                 "evidence": "Borel Tools offers the Gauge line.",
                 "evidence_offsets": {"char_start": 40, "char_end": 74, "surface_start": 0, "surface_end": 28}},
                {"subject": "d:borel tools", "predicate": "offers", "object": "d:gauge", "confidence": 0.5}]}


def graph(confidence: float = 0.9) -> dict:
    return G.from_engine_output(engine_output(confidence), "doc", Path("/x/doc.txt"), TEXT, "deterministic")


def test_names_types_and_spans() -> None:
    g = graph()
    assert [(e["name"], e["type"]) for e in g["entities"]][0] == ("Acme Widgets", "COMPANY")
    first = g["edges"][1]
    assert (first["subject"], first["predicate"], first["object"]) == ("Acme Widgets", "competes_with",
                                                                       "Borel Tools")
    assert g["edges"][0]["span"] is None          # the edge with no offsets sorts first and has no span


def test_hash_ignores_confidence_but_not_content() -> None:
    a, b = graph(0.9), graph(0.8)
    assert a["content_sha256"] == b["content_sha256"]
    other = engine_output()
    other["relationships"][0]["predicate"] = "acquired"
    c = G.from_engine_output(other, "doc", Path("/x/doc.txt"), TEXT, "deterministic")
    assert c["content_sha256"] != a["content_sha256"]
    assert G.run_hash({"a": "1", "b": "2"}) == G.run_hash({"b": "2", "a": "1"})


def test_summary_counts_and_examples() -> None:
    s = G.summarise([graph()], examples=2)
    assert s["entities_by_type"] == {"COMPANY": 2, "COMMERCIAL_OFFERING": 1}
    assert s["relationships_by_name"] == {"offers": 2, "competes_with": 1}
    assert len(s["example_edges"]) == 2


def test_paging_and_filters() -> None:
    edges = G.filter_edges([graph()], relationship="offers")
    assert len(edges) == 2
    p = G.page(edges, 0, 1)
    assert (p["total"], p["returned"], p["next_offset"]) == (2, 1, 1)
    assert G.page(edges, 1, 1)["next_offset"] is None
    assert G.page(edges, 0, 10_000)["returned"] == 2
    assert len(G.filter_edges([graph()], subject="acme")) == 1
    assert len(G.filter_edges([graph()], document="other")) == 0
    assert [e["name"] for e in G.filter_entities([graph()], type_="COMPANY", name="borel")] == ["Borel Tools"]


def test_trace_marks_the_evidence() -> None:
    g = graph()
    e = next(x for x in g["edges"] if x["predicate"] == "competes_with")
    t = G.trace(g, e, TEXT)
    assert t["marked"] == "[[Acme Widgets competes with Borel Tools]]."
    assert t["position"]["line"] == 1 and t["position"]["column"] == 1
    t2 = G.trace(g, e, "changed " + TEXT)
    assert "changed" in t2["note"] and "marked" not in t2 and "line" not in t2["position"]   # never a wrong place
    nospan = G.trace(g, g["edges"][0], TEXT)
    assert nospan["position"] is None and "no source span" in nospan["note"]
