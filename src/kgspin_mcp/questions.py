"""Questions over the finished runs in the output folder: an entity's neighbours, the edges between two entities,
and a search by relationship. No database and no LLM: the document graphs are read into memory on each call, which
suits a folder of tens of documents, not thousands.

Entities: the engine identifies an entity inside ONE document of ONE run (see ``graph``); its ``entity_id`` here is
``<run id>/<id in the document graph>``. The engine's output carries no identity shared across documents.

Name groups (the default): entities whose names have the same ``name_key`` and the same entity type are answered
together, across the documents in scope. This is a name match, not entity resolution: no list of known entities,
nothing fuzzy, nothing partial. Every answer says so in ``grouped_by`` and ``grouping_note``. With
``group_by_name=False`` every entity is its own group, so each document's entities are answered on their own.

Lookup: a query equal to an ``entity_id`` (or the id ``list_entities`` shows) addresses exactly that entity, never a
group. Any other query is a name, compared by ``name_key``. A name that fits more than one group (the same name
under two types, or, without grouping, in two documents) is answered with the candidates, to pick from.

Runs: with no ``run_id``, each source file is read from its most recent finished run of each result kind (engine
output and an assistant-proposed check are different kinds, and both are read), so extracting the same documents
again does not repeat their edges; ``scope`` lists the runs used and those superseded. Edges of different kinds are
never deduplicated: each carries its ``result_kind``.
"""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field

from kgspin_mcp import graph as G

#: per-edge fields of the document graph passed through as they are
EDGE_FIELDS = ("confidence", "admitted_by", "check")
MAX_CANDIDATES = 50
MAX_OTHER = 10
OTHER_NOTE = ("a hint only: names the server did NOT group with this one but that may name the same thing (see each "
              "why); the server merged none of them. Combine them only where the documents make it clear, say you "
              "combined them by your own judgement and which names, and keep each edge's source file and sentence")
WHY = ("same name, different type", "same name ignoring punctuation and &/and", "one name is the start of the other")
BY_NAME_NOTE = ("entities whose names match exactly (ignoring case and surrounding or repeated spaces) and whose "
                "type is the same are answered together across documents; this is a name match, not entity "
                "resolution: say so, and an entity_id addresses one document's entity alone")
STRICT_NOTE = ("grouping is off: each entity is one document's entity of one run, and same-named entities in other "
               "documents are separate")


DEGRADED_NOTE = ("degraded: a model did not load while this document ran, so its output is not reliable; a newer "
                 "good run of the same file replaces it, and extract runs it again")


def name_key(name: str) -> str:
    """Two names match when they are equal after Unicode NFKC normalization, case folding, and trimming spaces at
    both ends and collapsing runs of spaces inside to one."""
    return " ".join(unicodedata.normalize("NFKC", str(name)).casefold().split())


@dataclass
class Corpus:
    entities: dict[str, dict] = field(default_factory=dict)      # entity_id -> entity
    edges: list[dict] = field(default_factory=list)
    scope: dict = field(default_factory=dict)


def _recency(i: int, manifest: dict) -> tuple:
    # ``runs`` comes newest first; a run's finish time decides, its place in the list breaks ties
    return (manifest.get("finished") or manifest.get("started") or 0.0, -i)


def build(runs: Iterable[tuple[str, dict, list[dict]]], skipped: list[dict] | None = None) -> Corpus:
    """The entities and edges of ``runs`` (``(run_id, run manifest, document graphs)`` each, newest first), each
    source file read from its most recent run of each result kind."""
    runs = list(runs)
    # (source file, kind) -> ((not degraded, recency), run id): a degraded document never supersedes a good one
    latest: dict[tuple, tuple[tuple, str]] = {}
    for i, (run_id, manifest, graphs) in enumerate(runs):
        by_label = manifest.get("documents_by_label") or {}
        for g in graphs:
            good = by_label.get(g["document"]["label"], {}).get("status") != "degraded"
            r, k = ((good, *_recency(i, manifest)), run_id), (g["document"]["path"], g.get("kind"))
            latest[k] = max(latest.get(k, r), r)
    c = Corpus()
    used: list[str] = []
    degraded_docs: list[dict] = []
    superseded: dict[str, dict] = {}
    n_docs = 0
    for run_id, manifest, graphs in runs:
        by_label = manifest.get("documents_by_label") or {}
        for g in graphs:
            label, path = g["document"]["label"], g["document"]["path"]
            newer = latest[(path, g.get("kind"))][1]
            if newer != run_id:
                s = superseded.setdefault(run_id, {"run_id": run_id, "documents": [], "superseded_by": set()})
                s["documents"].append(label)
                s["superseded_by"].add(newer)
                continue
            if run_id not in used:
                used.append(run_id)
            n_docs += 1
            where = {"run_id": run_id, "document": label, "source_file": path}
            local: dict[str, dict] = {}
            for e in g["entities"]:
                rec = {"entity_id": f"{run_id}/{e['id']}", "name": e["name"], "type": e["type"], **where}
                c.entities[rec["entity_id"]] = local[e["id"]] = rec
            kind = G.KIND_LABELS.get(g.get("kind", ""), g.get("kind"))
            degraded = by_label.get(label, {}).get("status") == "degraded"
            if degraded:
                degraded_docs.append({"run_id": run_id, "document": label, "source_file": path,
                                      "why": DEGRADED_NOTE})
            for e in g["edges"]:
                c.edges.append({
                    **where, "result_kind": kind, "edge_id": e["id"],
                    "subject": _end(local, e.get("subject_id"), e["subject"]), "relationship": e["predicate"],
                    "object": _end(local, e.get("object_id"), e["object"]),
                    "sentence": e["sentence"], "span": e.get("span"),
                    **{k: e[k] for k in EDGE_FIELDS if e.get(k) is not None},
                    **({"document_degraded": True} if degraded else {})})
    c.scope = {"runs_used": used, "documents_read": n_docs}
    if degraded_docs:
        c.scope["degraded_documents"] = degraded_docs
    if superseded:
        c.scope["runs_superseded"] = [{**s, "superseded_by": sorted(s["superseded_by"])}
                                      for s in superseded.values()]
        c.scope["rule"] = ("each source file is read from its most recent finished run of each result kind; "
                           "runs of other kinds are read too, not superseded")
    if skipped:
        c.scope["runs_skipped"] = skipped
    return c


def _end(local: dict[str, dict], eid: str | None, name: str) -> dict:
    rec = local.get(eid) if eid else None
    if rec is None:
        return {"entity_id": None, "name": name, "type": None}
    return {"entity_id": rec["entity_id"], "name": rec["name"], "type": rec["type"]}


# ------------------------------------------------------------------------------------------ groups
def _gkey(end: dict, where: dict, by_name: bool) -> tuple:
    """The group an entity (or an edge end, with its edge as ``where``) belongs to."""
    if by_name:
        return ("name", name_key(end["name"]), end["type"])
    if end["entity_id"] is not None:
        return ("entity", end["entity_id"])
    return ("unrecorded", where["run_id"], where["document"], name_key(end["name"]))


def _is_id(query: str, ent: dict) -> bool:
    q = query.strip()
    return q in (ent["entity_id"], ent["entity_id"].split("/", 1)[1])


def _member(ent: dict) -> dict:
    return {k: ent[k] for k in ("entity_id", "name", "run_id", "document", "source_file")}


def _group(members: list[dict], end: dict | None = None) -> dict:
    """A group as answers show it: its name (the members' most frequent spelling), type and members."""
    members = sorted(members, key=lambda e: (e["source_file"], e["run_id"], e["entity_id"]))
    names = Counter(e["name"] for e in members) or Counter([end["name"]] if end else [])
    name = sorted(names.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
    type_ = members[0]["type"] if members else (end or {}).get("type")
    return {"name": name, "type": type_, "members_total": len(members),
            "members": [_member(e) for e in members[:MAX_CANDIDATES]]}


def _resolve(c: Corpus, query: str, type_: str | None, by_name: bool) -> tuple[set | None, dict | None, dict | None]:
    """``(group keys, group, None)`` when ``query`` names exactly one group, else ``(None, None, answer)``."""
    hits = [e for e in c.entities.values() if _is_id(query, e)]
    if len(hits) == 1:                                     # an entity_id: that entity alone
        key = ("entity", hits[0]["entity_id"])
        return {key}, {**_group(hits), "addressed_by": "entity_id"}, None
    k = name_key(query)
    groups: dict[tuple, list[dict]] = {}
    for e in c.entities.values():
        if name_key(e["name"]) == k and (not type_ or e["type"] == type_):
            groups.setdefault(_gkey(e, e, by_name), []).append(e)
    if len(groups) == 1:
        key, members = next(iter(groups.items()))
        return {key}, _group(members), None
    if not groups:
        return None, None, {"status": "no_match", "query": query, **({"type": type_} if type_ else {}),
                            "note": "names match whole, ignoring case and spaces at the ends; an entity_id "
                                    "matches exactly. list_entities (with name=) finds partial names in one run"}
    cards = []
    for key, members in sorted(groups.items(), key=lambda kv: str(kv[0])):
        cards.append({**_group(members), "edges": sum(1 for _ in _touching(c, {key}, by_name))})
    why = ("the same name under different types is not grouped" if by_name
           else "grouping is off, so each document's entity is separate")
    ask = ("Which of these did you mean? Then call again with type= set to its type, or with one member's "
           "entity_id for that document alone." if by_name
           else "Which of these did you mean? Then call again with its member's entity_id.")
    return None, None, {"status": "ambiguous", "query": query, "candidates_total": len(cards),
                        "candidates": cards[:MAX_CANDIDATES], "note": f"{len(cards)} candidates: {why}",
                        "ask_the_user": ask}


def _touching(c: Corpus, keys: set, by_name: bool) -> Iterable[tuple[str, dict]]:
    """``(seat, edge)`` for each edge with an end in ``keys`` (the subject seat first)."""
    for e in c.edges:
        if _in(e["subject"], e, keys, by_name):
            yield "subject", e
        elif _in(e["object"], e, keys, by_name):
            yield "object", e


def _end_key(end: dict, keys: set) -> bool:
    return end["entity_id"] is not None and ("entity", end["entity_id"]) in keys


def _header(by_name: bool) -> dict:
    return {"grouped_by": "name" if by_name else "none", "grouping_note": BY_NAME_NOTE if by_name else STRICT_NOTE}


# ------------------------------------------------------------------------------------------ near-name hints
def _loose(key: str) -> list[str]:
    return "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in key.replace("&", " and ")).split()


def other_candidates(c: Corpus, name: str, type_: str | None, by_name: bool,
                     limit: int = MAX_OTHER) -> tuple[list[dict], int]:
    """Name groups not grouped with ``name`` (of ``type_``, or any type when None) whose name is the same under
    another type, the same once punctuation is dropped and "&" read as "and", or whose words begin the other's."""
    if not by_name:
        return [], 0
    key = name_key(name)
    loose = _loose(key)
    groups: dict[tuple, list[dict]] = {}
    for e in c.entities.values():
        groups.setdefault((name_key(e["name"]), e["type"]), []).append(e)
    hits: dict[tuple, str] = {}
    for k, t in groups:
        if k == key and (type_ is None or t == type_):
            continue                                       # the group itself
        other = _loose(k)
        n = min(len(loose), len(other))
        if k == key:
            hits[(k, t)] = WHY[0]
        elif loose and other == loose:
            hits[(k, t)] = WHY[1]
        elif n and loose[:n] == other[:n]:
            hits[(k, t)] = WHY[2]
    if not hits:
        return [], 0
    edges: Counter[tuple] = Counter()
    for e in c.edges:
        for end in {_gkey(e["subject"], e, True), _gkey(e["object"], e, True)}:
            if end[1:] in hits:
                edges[end[1:]] += 1
    order = sorted(hits, key=lambda g: (WHY.index(hits[g]), -edges[g], g[0], str(g[1])))
    return [{**_group(groups[g]), "edges": edges[g], "why": hits[g]} for g in order[:limit]], len(hits)


def _with_others(out: dict, found: list[tuple[str | None, list[dict], int]]) -> dict:
    items = [{**({"for": side} if side else {}), **o} for side, others, _ in found for o in others]
    out["other_candidates_total"] = sum(n for _, _, n in found)
    out["other_candidates"] = items
    if items:
        out["other_candidates_note"] = OTHER_NOTE
    return out


# ------------------------------------------------------------------------------------------ the three questions
def neighbours(c: Corpus, query: str, relationship: str | None, offset: int, limit: int,
               type_: str | None = None, by_name: bool = True) -> dict:
    keys, group, answer = _resolve(c, query, type_, by_name)
    head = _header(by_name)
    if keys is None:
        return {**answer, **head, "scope": c.scope}
    items = []
    nb: dict[tuple, dict] = {}
    for seat, e in _touching(c, keys, by_name):
        if relationship and e["relationship"] != relationship:
            continue
        other = e["object"] if seat == "subject" else e["subject"]
        items.append({"direction": "outgoing" if seat == "subject" else "incoming", "neighbour": other, **e})
        nk = _gkey(other, e, by_name)
        slot = nb.setdefault(nk, {"end": other, "edges": 0, "members": {}})
        slot["edges"] += 1
        if other["entity_id"]:
            slot["members"][other["entity_id"]] = c.entities[other["entity_id"]]
    groups = [{**_group(list(v["members"].values()), v["end"]), "edges": v["edges"]} for v in nb.values()]
    groups.sort(key=lambda g: (-g["edges"], g["name"].casefold()))
    out = {"status": "ok", **head, "entity": group, "neighbours_total": len(groups),
           "neighbours": groups[:MAX_CANDIDATES], **G.page(items, offset, limit)}
    if "addressed_by" not in group:
        _with_others(out, [(None, *other_candidates(c, group["name"], group["type"], by_name))])
    return {**out, "scope": c.scope}


def between(c: Corpus, query_a: str, query_b: str, relationship: str | None, offset: int, limit: int,
            type_a: str | None = None, type_b: str | None = None, by_name: bool = True) -> dict:
    head = _header(by_name)
    ka, a, answer = _resolve(c, query_a, type_a, by_name)
    if ka is None:
        return {**answer, "side": "entity_a", **head, "scope": c.scope}
    kb, b, answer = _resolve(c, query_b, type_b, by_name)
    if kb is None:
        return {**answer, "side": "entity_b", **head, "scope": c.scope}
    if _ids(c, ka, by_name) & _ids(c, kb, by_name):
        return {"status": "same_entity", **head, "entity_a": a, "entity_b": b,
                "note": "both queries name the same entity or name group", "scope": c.scope}
    items = []
    for e in c.edges:
        if relationship and e["relationship"] != relationship:
            continue
        s_a, o_a = _in(e["subject"], e, ka, by_name), _in(e["object"], e, ka, by_name)
        s_b, o_b = _in(e["subject"], e, kb, by_name), _in(e["object"], e, kb, by_name)
        if s_a and o_b:
            items.append({"direction": "a_to_b", **e})
        elif s_b and o_a:
            items.append({"direction": "b_to_a", **e})
    out = {"status": "ok", **head, "entity_a": a, "entity_b": b, **G.page(items, offset, limit)}
    docs_a = {(m["run_id"], m["document"]) for m in a["members"]}
    docs_b = {(m["run_id"], m["document"]) for m in b["members"]}
    if not docs_a & docs_b:
        out["note"] = ("no document in scope names both, and an edge only joins two entities of the same "
                       "document")
    _with_others(out, [(side, *other_candidates(c, g["name"], g["type"], by_name))
                       for side, g in (("entity_a", a), ("entity_b", b)) if "addressed_by" not in g])
    return {**out, "scope": c.scope}


def _in(end: dict, where: dict, keys: set, by_name: bool) -> bool:
    return _gkey(end, where, by_name) in keys or _end_key(end, keys)


def _ids(c: Corpus, keys: set, by_name: bool) -> set[str]:
    return {e["entity_id"] for e in c.entities.values() if _in(e, e, keys, by_name)}


def find(c: Corpus, relationship: str, subject: str | None, object_: str | None, subject_type: str | None,
         object_type: str | None, offset: int, limit: int, by_name: bool = True) -> dict:
    items = []
    for e in c.edges:
        if e["relationship"] != relationship:
            continue
        if subject_type and e["subject"]["type"] != subject_type:
            continue
        if object_type and e["object"]["type"] != object_type:
            continue
        if subject and not _end_names(subject, e["subject"]):
            continue
        if object_ and not _end_names(object_, e["object"]):
            continue
        items.append(e)
    out = {"relationship": relationship, **_header(by_name), **G.page(items, offset, limit)}
    if not items and not any(e["relationship"] == relationship for e in c.edges):
        out["relationships_present"] = sorted({e["relationship"] for e in c.edges})
    for seat, q in (("subject", subject), ("object", object_)):
        if not q:
            continue
        found: dict[tuple, dict] = {}
        for e in items:
            end = e[seat]
            slot = found.setdefault(_gkey(end, e, by_name), {"end": end, "edges": 0, "members": {}})
            slot["edges"] += 1
            if end["entity_id"]:
                slot["members"][end["entity_id"]] = c.entities[end["entity_id"]]
        out[f"{seat}_groups"] = [{**_group(list(v["members"].values()), v["end"]), "edges": v["edges"]}
                                 for _, v in sorted(found.items(), key=lambda kv: str(kv[0]))][:MAX_CANDIDATES]
    named = [(seat, q, t) for seat, q, t in (("subject", subject, subject_type), ("object", object_, object_type))
             if q and not any(_is_id(q, e) for e in c.entities.values())]
    if named and by_name:
        _with_others(out, [(seat, *other_candidates(c, q, t, by_name)) for seat, q, t in named])
    return {**out, "scope": c.scope}


def _end_names(query: str, end: dict) -> bool:
    if end["entity_id"] is not None and _is_id(query, end):
        return True
    return name_key(query) == name_key(end["name"])
