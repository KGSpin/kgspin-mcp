"""The graph of one document, in one compact form for every kind of result, and what the read-back tools do with it.

A *document graph* is written next to the engine's own output as ``<label>-graph.json``::

    {"format": "kgspin-mcp-graph/2", "kind": "deterministic" | "llm" | "assistant-proposed",
     "document": {"label", "sha256", "chars"}, "content_sha256": "...",
     "entities": [{"id", "name", "type", "span": [start, end], "engine_id"}],
     "edges": [{"id", "subject", "subject_id", "predicate", "object", "object_id", "sentence",
                "span": {...} | null, ...}]}

An entity's ``id`` is derived from the identity its producer gave it inside the document: the engine's
``object_id`` (kept as ``engine_id``), or, for assistant-proposed graphs, the checker's (name, type) key. An edge's
``subject_id`` / ``object_id`` name the entities it joins (null when an endpoint has no entity record). These
identities are per document: the engine's output carries no identity shared across documents.

The file holds what the graph says and nothing about where or when it was made: no file path and no timing (the
document's path, the run's times and each document's engine time are in the run record, ``run.json``). So two runs
on the same inputs write byte-identical graph files, wherever the documents are. In memory, a graph read back
carries ``document.path`` again, filled in from the run record it was checked against.

``content_sha256`` covers what the graph says (entities, each edge's triple, sentence and span) and nothing about
how sure the engine was or how long it took, so two runs of a deterministic pipeline on the same inputs give the
same hash.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

GRAPH_FORMAT = "kgspin-mcp-graph/2"
#: per-edge fields shown but kept out of the content hash (scores can differ in their last digits across machines)
UNHASHED_EDGE_KEYS = ("confidence", "admitted_by", "check")
KIND_LABELS = {
    "deterministic": "deterministic engine output",
    "llm": "LLM pipeline output (the engine checked it; a re-run can differ)",
    "assistant-proposed": "ASSISTANT-PROPOSED: written by the chat assistant and checked by the engine's evidence "
                          "validator; not deterministic engine output",
}


def canonical_sha256(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
                          .encode("utf-8")).hexdigest()


def edge_id(doc: str, s: str, p: str, o: str, start: Any, sentence: str, ordinal: int = 0) -> str:
    """Stable across runs: the document, the triple, the evidence start and the evidence sentence's hash; the
    ordinal (the edge's place among edges equal in all of those, in sorted order) is added only for such
    duplicates."""
    sent = hashlib.sha256(sentence.encode("utf-8")).hexdigest()[:16]
    body = f"{doc}|{s}|{p}|{o}|{start}|{sent}" + (f"|{ordinal}" if ordinal else "")
    return hashlib.sha256(body.encode()).hexdigest()[:10]


def entity_id(doc: str, identity: str) -> str:
    """The id of the entity a producer identified as ``identity`` inside document ``doc``."""
    return hashlib.sha256(f"{doc}|{identity}".encode()).hexdigest()[:10]


#: exactly what :func:`content_hash` covers (the determinism check compares it)
HASH_COVERS = ("every entity's name, type and span, and every edge's id, subject and object names, subject and object "
               "entity ids, relationship, sentence and span; not timings, file paths, confidence scores or what "
               "admitted the edge")


def content_hash(graph: dict) -> str:
    body = {"entities": [{k: e.get(k) for k in ("name", "type", "span")} for e in graph["entities"]],
            "edges": [{k: v for k, v in e.items() if k not in UNHASHED_EDGE_KEYS} for e in graph["edges"]]}
    return canonical_sha256(body)


def _span(off: Any) -> dict | None:
    """The engine's ``evidence_offsets`` as a span record, or None when the edge carries none."""
    if not isinstance(off, dict) or not all(isinstance(off.get(k), int) for k in ("char_start", "char_end")):
        return None
    out = {"char_start": off["char_start"], "char_end": off["char_end"]}
    for k in ("surface_start", "surface_end"):
        if isinstance(off.get(k), int):
            out[k] = off[k]
    return out


def from_engine_output(output: dict, label: str, doc_path: Path, text: str, kind: str) -> dict:
    """The document graph of one engine output file (``<label>-output.json``)."""
    names: dict[str, str] = {}
    ids: dict[str, str] = {}
    entities = []
    for e in output.get("admitted_entities") or []:
        oid = str(e.get("object_id"))
        name = str(e.get("surface"))
        names[oid] = name
        ids[oid] = entity_id(label, oid)
        type_ = str(e.get("verdict") or "").removeprefix("typed:")
        span = e.get("span")
        entities.append({"id": ids[oid], "name": name, "type": type_,
                         "span": list(span) if isinstance(span, (list, tuple)) else None, "engine_id": oid})
    edges = []
    for r in output.get("relationships") or []:
        s = names.get(str(r.get("subject")), str(r.get("subject")).split(":", 1)[-1])
        o = names.get(str(r.get("object")), str(r.get("object")).split(":", 1)[-1])
        p = str(r.get("predicate", ""))
        span = _span(r.get("evidence_offsets"))
        sentence = r.get("evidence") or (text[span["char_start"]:span["char_end"]] if span else "")
        rp = r.get("rule_provenance") or {}
        conf = r.get("confidence")
        edges.append({"id": "", "subject": s,
                      "subject_id": ids.get(str(r.get("subject"))), "predicate": p,
                      "object": o, "object_id": ids.get(str(r.get("object"))), "sentence": sentence, "span": span,
                      "confidence": round(conf, 4) if isinstance(conf, float) else conf,
                      "admitted_by": {"evidence": r.get("evidence_source"),
                                      "producers": sorted((r.get("producers") or {}).keys()),
                                      "step": rp.get("formation_step") or rp.get("step"),
                                      "ledger_event_id": (r.get("decision") or {}).get("ledger_event_id")}})
    entities.sort(key=lambda e: (e["span"] or [0])[0:1] + [e["name"]])
    edges.sort(key=lambda e: ((e["span"] or {}).get("char_start", -1), e["subject"], e["predicate"], e["object"],
                              e["sentence"], canonical_sha256(e)))
    seen: dict[str, int] = {}
    for e in edges:
        base = edge_id(label, e["subject"], e["predicate"], e["object"], (e["span"] or {}).get("char_start"),
                       e["sentence"])
        n = seen.get(base, 0)
        seen[base] = n + 1
        e["id"] = edge_id(label, e["subject"], e["predicate"], e["object"], (e["span"] or {}).get("char_start"),
                          e["sentence"], n)
    graph = {"format": GRAPH_FORMAT, "kind": kind,
             "document": {"label": label, "path": str(doc_path), "chars": len(text),
                          "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()},
             "pipeline": output.get("flow"), "flow_sha256": output.get("flow_sha256"),
             "entities": entities, "edges": edges}
    graph["content_sha256"] = content_hash(graph)
    return graph


def dumps(graph: dict) -> bytes:
    """A document graph as the bytes of its file: without the document's path (the run record holds it)."""
    doc = {k: v for k, v in graph["document"].items() if k != "path"}
    return (json.dumps({**graph, "document": doc}, indent=1, ensure_ascii=False) + "\n").encode("utf-8")


def loads(data: bytes, name: str) -> dict:
    """A document graph read back from its file's bytes; refused unless it has the shape this server writes (it
    is data from the output folder, checked, never trusted as it is)."""
    try:
        g = json.loads(data)
    except ValueError:
        raise ValueError(f"{name} is not JSON") from None
    if not isinstance(g, dict) or g.get("format") != GRAPH_FORMAT:
        raise ValueError(f"{name} is not a {GRAPH_FORMAT} document graph (run extract again with force=true)")
    doc = g.get("document")
    if not (isinstance(doc, dict) and all(isinstance(doc.get(k), str) for k in ("label", "sha256"))
            and isinstance(doc.get("path", ""), str)
            and isinstance(g.get("entities"), list) and isinstance(g.get("edges"), list)
            and all(isinstance(e, dict) for e in g["entities"] + g["edges"])):
        raise ValueError(f"{name} does not have the shape of a document graph this server writes")
    return g


def run_hash(doc_hashes: dict[str, str]) -> str:
    """One hash over every document graph of a run (by label)."""
    return canonical_sha256(sorted(doc_hashes.items()))


def summarise(graphs: Iterable[dict], examples: int = 5) -> dict:
    """Counts by entity type and relationship, and a few edges with their sentence."""
    graphs = list(graphs)
    types: Counter[str] = Counter()
    preds: Counter[str] = Counter()
    sample = []
    for g in graphs:
        types.update(e["type"] for e in g["entities"])
        preds.update(e["predicate"] for e in g["edges"])
    # examples: round-robin over documents so a folder's summary shows more than its first file
    queues = [[(g["document"]["label"], e) for e in g["edges"]] for g in graphs]
    while len(sample) < examples and any(queues):
        for q in queues:
            if q and len(sample) < examples:
                label, e = q.pop(0)
                sample.append({"document": label, "edge_id": e["id"],
                               "triple": f"{e['subject']} -[{e['predicate']}]-> {e['object']}",
                               "sentence": _clip(e["sentence"], 240)})
    return {"documents": len(graphs), "entities": sum(types.values()), "relationships": sum(preds.values()),
            "entities_by_type": dict(types.most_common()), "relationships_by_name": dict(preds.most_common()),
            "example_edges": sample}


def _clip(s: str, n: int) -> str:
    s = " ".join(str(s).split())
    return s if len(s) <= n else s[: n - 1] + "…"


def _contains(hay: str, needle: str | None) -> bool:
    return not needle or needle.casefold() in str(hay).casefold()


def page(items: list, offset: int, limit: int, max_limit: int = 200) -> dict:
    limit = max(1, min(int(limit), max_limit))
    offset = max(0, int(offset))
    chunk = items[offset: offset + limit]
    nxt = offset + len(chunk)
    return {"total": len(items), "offset": offset, "returned": len(chunk),
            "next_offset": nxt if nxt < len(items) else None, "items": chunk}


def filter_edges(graphs: list[dict], document: str | None = None, relationship: str | None = None,
                 subject: str | None = None, object_: str | None = None, text: str | None = None) -> list[dict]:
    out = []
    for g in graphs:
        label = g["document"]["label"]
        if document and document != label:
            continue
        for e in g["edges"]:
            if relationship and e["predicate"] != relationship:
                continue
            if not (_contains(e["subject"], subject) and _contains(e["object"], object_)
                    and _contains(e["sentence"], text)):
                continue
            out.append({"document": label, "edge_id": e["id"], "subject": e["subject"],
                        "relationship": e["predicate"], "object": e["object"],
                        "sentence": _clip(e["sentence"], 300), "has_source_span": e["span"] is not None})
    return out


def filter_entities(graphs: list[dict], document: str | None = None, type_: str | None = None,
                    name: str | None = None) -> list[dict]:
    out = []
    for g in graphs:
        label = g["document"]["label"]
        if document and document != label:
            continue
        for e in g["entities"]:
            if type_ and e["type"] != type_:
                continue
            if not _contains(e["name"], name):
                continue
            out.append({"document": label, "entity_id": e["id"], "name": e["name"], "type": e["type"],
                        "span": e["span"]})
    return out


def _line_col(text: str, offset: int) -> dict:
    line = text.count("\n", 0, offset) + 1
    col = offset - (text.rfind("\n", 0, offset) + 1) + 1
    return {"line": line, "column": col}


def trace(graph: dict, edge: dict, text: str | None) -> dict:
    """One edge with its source sentence, the span of the evidence marked ``[[ ]]`` in it, and its position."""
    out = {"document": graph["document"]["label"], "document_path": graph["document"]["path"],
           "result_kind": KIND_LABELS.get(graph.get("kind", ""), graph.get("kind")),
           "edge_id": edge["id"], "triple": f"{edge['subject']} -[{edge['predicate']}]-> {edge['object']}",
           "sentence": edge["sentence"]}
    sp = edge.get("span")
    if not sp:
        out["position"] = None
        out["note"] = "this edge carries no source span (its pipeline recorded no located evidence)"
    else:
        cs, ce = sp["char_start"], sp["char_end"]
        out["position"] = {"char_start": cs, "char_end": ce}
        if text is not None and hashlib.sha256(text.encode("utf-8")).hexdigest() != graph["document"]["sha256"]:
            text = None                 # a changed document's positions are never shown: a wrong one is worse
        if text is None:
            out["note"] = ("the source document could not be read with the content this result recorded (it is "
                           "missing, outside the folders the server may read, or changed since): no line, column "
                           "or marked evidence is shown")
        else:
            out["position"].update(_line_col(text, cs))
            ss, se = sp.get("surface_start"), sp.get("surface_end")
            if isinstance(ss, int) and isinstance(se, int) and 0 <= ss <= se <= ce - cs:
                a, b = cs + ss, cs + se
                out["marked"] = text[cs:a] + "[[" + text[a:b] + "]]" + text[b:ce]
                out["position"]["evidence_start"], out["position"]["evidence_end"] = a, b
            else:
                out["marked"] = "[[" + text[cs:ce] + "]]"
            out["text_at_position"] = text[cs:ce]
    for k in ("confidence", "admitted_by", "check"):
        if edge.get(k) is not None:
            out[k] = edge[k]
    return out
