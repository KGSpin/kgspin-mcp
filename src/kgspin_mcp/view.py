"""The report page: one self-contained HTML file per view of the finished runs, filled by the server from the run
files.

What a view holds (its *data block*, embedded in the page as canonical JSON): the runs shown and their records, the
documents, counts, the graph's nodes and edges with their server-computed positions, each edge's ``trace_edge``
result, the assistant-proposed checks, an answer-key comparison when there is one, and the three slots the chat
assistant may fill (question, answer, cited edge ids). ``view_sha256`` is the sha256 of the data block's text.

Determinism: nothing in a view comes from the clock, a random source or an unordered collection; every list is
sorted. The same run files and the same arguments give a byte-identical page and the same ``view_sha256``.

One renderer, two wrappers: the page is drawn in the browser by one script (``shell``) from the data block alone.
The standalone file embeds the data block; the MCP App resource is the same shell with no data, and receives the
data block from the ``render_view`` tool result. Positions are computed here, never in the browser.

Self-contained: all CSS and script are inline, the graph is inline SVG, and nothing is loaded from anywhere; the
page works with the network off.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from kgspin_mcp import graph as G
from kgspin_mcp import questions as Q
from kgspin_mcp import shell

VIEW_FORMAT = "kgspin-mcp-view/1"
#: everything the data block (and so view_sha256) is computed from
DEPENDS_ON = ("the run records and document graphs of the runs shown, the source documents' text (for the evidence), "
              "the saved determinism record of each run, the bundle's relationship definitions, the answer key file "
              "when one is attached, the arguments of the call, and the kgspin-mcp, kgspin-core and kgspin-blueprint "
              "versions installed when the page was made")
#: at most this many edges in one view (the page carries every edge with its evidence)
MAX_VIEW_EDGES = 2000
#: at most this many edges get a Mermaid preview
MERMAID_MAX_EDGES = 30
#: leaf entities are shown when the page opens up to this many edges (a toggle shows or hides them)
LEAVES_SHOWN_MAX_EDGES = 30
KIND_SHORT = {"deterministic": "engine", "llm": "llm", "assistant-proposed": "assistant-proposed"}
PALETTE = ("#1f77b4", "#d62728", "#2ca02c", "#9467bd", "#8c564b", "#e377c2", "#17becf", "#bcbd22", "#ff7f0e",
           "#7f7f7f")
TYPE_PALETTE = ("#4c72b0", "#55a868", "#c44e52", "#8172b2", "#ccb974", "#64b5cd", "#937860", "#da8bc3", "#8c8c8c",
                "#e5ae38")
UNTYPED = "(no entity record)"


# ------------------------------------------------------------------------------------------ the model
def _kind_of(label: str) -> str:
    for k, v in G.KIND_LABELS.items():
        if v == label:
            return k
    return label


def _node_key(end: dict) -> tuple[str, str]:
    return (Q.name_key(end["name"]), end.get("type") or "")


def model(runs: list[tuple[str, dict, list[dict]]], corpus: Q.Corpus,
          read_text: Callable[[str], str | None]) -> dict:
    """Nodes (name groups) and edges (with their ``trace_edge`` result) of the runs in ``corpus``."""
    graphs = {(rid, g["document"]["label"]): g for rid, _, gs in runs for g in gs}
    raw = {(rid, g["document"]["label"], e["id"]): e for rid, _, gs in runs for g in gs for e in g["edges"]}
    groups: dict[tuple, dict] = {}

    def slot(end: dict) -> dict:
        return groups.setdefault(_node_key(end), {"names": Counter(), "unrecorded": Counter(),
                                                  "type": end.get("type"), "members": {}, "files": set()})

    for ent in corpus.entities.values():
        s = slot(ent)
        s["names"][ent["name"]] += 1
        s["members"][ent["entity_id"]] = {k: ent[k] for k in ("entity_id", "run_id", "document", "source_file")}
        s["files"].add(Path(ent["source_file"]).name)
    texts: dict[str, str | None] = {}
    edges = []
    for e in corpus.edges:
        for end in (e["subject"], e["object"]):
            s = slot(end)
            if end["entity_id"] is None:
                s["unrecorded"][end["name"]] += 1
            s["files"].add(Path(e["source_file"]).name)
        g = graphs[(e["run_id"], e["document"])]
        path = g["document"]["path"]
        if path not in texts:
            texts[path] = read_text(path)
        trace = {"run_id": e["run_id"], **G.trace(g, raw[(e["run_id"], e["document"], e["edge_id"])], texts[path])}
        span = e.get("span") or {}
        edges.append({"uid": f"{e['run_id']}/{e['edge_id']}", "edge_id": e["edge_id"], "run_id": e["run_id"],
                      "kind": KIND_SHORT.get(_kind_of(e["result_kind"]), "engine"),
                      "subject": e["subject"]["name"], "subject_type": e["subject"]["type"],
                      "relationship": e["relationship"], "object": e["object"]["name"],
                      "object_type": e["object"]["type"], "source_file": e["source_file"],
                      "document": e["document"], "char_start": span.get("char_start"),
                      "char_end": span.get("char_end"), "sentence": e["sentence"],
                      "_s": _node_key(e["subject"]), "_o": _node_key(e["object"]), "trace": trace,
                      **({"degraded": Q.DEGRADED_NOTE} if e.get("document_degraded") else {})})
    order = sorted(groups, key=lambda k: (k[1] or "￿", k[0]))
    ids = {k: f"n{i + 1}" for i, k in enumerate(order)}
    nodes = []
    for k in order:
        s = groups[k]
        name = sorted((s["names"] or s["unrecorded"]).items(), key=lambda kv: (-kv[1], kv[0]))[0][0]
        members = sorted(s["members"].values(), key=lambda m: (m["source_file"], m["run_id"], m["entity_id"]))
        nodes.append({"id": ids[k], "name": name, "type": s["type"], "grouped_by": "name",
                      "members_total": len(members), "members": members, "files": sorted(s["files"])})
    for e in edges:
        e["source"], e["target"] = ids[e.pop("_s")], ids[e.pop("_o")]
    edges.sort(key=lambda e: (e["source_file"], e["char_start"] if e["char_start"] is not None else -1,
                              e["subject"], e["relationship"], e["object"], e["kind"], e["run_id"], e["edge_id"]))
    return {"nodes": nodes, "edges": edges}


# ------------------------------------------------------------------------------------------ layout
BOX_H, LEAF_H, GAP_Y, LEAF_INDENT, COL_GAP, MARGIN = 22.0, 18.0, 10.0, 18.0, 110.0, 24.0
CHAR_W, LEAF_CHAR_W, PAD = 7.2, 7.2, 18.0
#: the narrow placement: layers run top to bottom, each layer's entities wrapped into rows at most this wide
DOWN_WIDTH, UNIT_GAP, LAYER_GAP = 640.0, 18.0, 58.0
#: graphs up to this many edges also get the narrow placement (larger ones scroll sideways)
DOWN_MAX_EDGES = 30
SWEEPS = 4
LAYOUT_RULE = ("layered, left to right: a node's column is the length of the longest chain of directed relationships "
               "(subject to object) that leads to it, cycles broken in node order; nodes with only undirected "
               "relationships join the column of their first neighbour; within a column, nodes start in order of "
               "entity type then name key and are reordered by " + str(SWEEPS) + " fixed barycentre sweeps; an entity "
               "linked to one other entity only, as the object of directed relationships, is drawn under that "
               "entity (a leaf, which can be hidden). For " + str(DOWN_MAX_EDGES) + " edges or fewer the server also "
               "computes a narrow placement of the same layers, top to bottom, each layer's entities wrapped into "
               "rows at most " + str(int(DOWN_WIDTH)) + " px wide; the page draws whichever fits its frame at full "
               "size and otherwise scrolls sideways, so names are never shrunk")


def _f(x: float) -> str:
    return f"{x:.1f}"


def _width(name: str, leaf: bool) -> float:
    return len(name) * (LEAF_CHAR_W if leaf else CHAR_W) + PAD


def _leaves(nodes: list[dict], edges: list[dict]) -> dict[str, str]:
    """``leaf id -> parent id``: nodes that are only ever the object of directed edges from one other node."""
    touch: dict[str, list[dict]] = {}
    for e in edges:
        touch.setdefault(e["source"], []).append(e)
        if e["target"] != e["source"]:
            touch.setdefault(e["target"], []).append(e)
    out = {}
    for n in nodes:
        es = touch.get(n["id"], [])
        parents = {e["source"] for e in es}
        if es and all(e["target"] == n["id"] and e.get("directed", True) for e in es) and len(parents) == 1 \
                and n["id"] not in parents:
            out[n["id"]] = parents.pop()
    return {k: v for k, v in out.items() if v not in out}


def _ranks(main: list[str], edges: list[dict], order: dict[str, int]) -> dict[str, int]:
    ms = set(main)
    out_d: dict[str, list[str]] = {m: [] for m in main}
    adj: dict[str, set[str]] = {m: set() for m in main}
    for e in edges:
        s, t = e["source"], e["target"]
        if s in ms and t in ms and s != t:
            adj[s].add(t)
            adj[t].add(s)
            if e.get("directed", True):
                out_d[s].append(t)
    for m in main:
        out_d[m] = sorted(set(out_d[m]), key=order.get)
    # cycle break: depth-first in node order; an edge back to a node on the current path is ignored
    forward: dict[str, list[str]] = {m: [] for m in main}
    state: dict[str, int] = {}
    for root in main:
        if root in state:
            continue
        stack = [(root, iter(out_d[root]))]
        state[root] = 1
        while stack:
            v, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                state[v] = 2
                stack.pop()
            elif state.get(nxt) == 1:
                continue
            else:
                forward[v].append(nxt)
                if nxt not in state:
                    state[nxt] = 1
                    stack.append((nxt, iter(out_d[nxt])))
    indeg = {m: 0 for m in main}
    for v in main:
        for t in forward[v]:
            indeg[t] += 1
    rank = {m: 0 for m in main}
    ready = sorted((m for m in main if indeg[m] == 0), key=order.get)
    while ready:
        v = ready.pop(0)
        for t in forward[v]:
            rank[t] = max(rank[t], rank[v] + 1)
            indeg[t] -= 1
            if indeg[t] == 0:
                ready.append(t)
                ready.sort(key=order.get)
    anchored = {v for v in main if forward[v]} | {t for v in main for t in forward[v]}
    for _ in range(len(main)):
        changed = False
        for v in main:
            if v in anchored:
                continue
            near = sorted((t for t in adj[v] if t in anchored), key=order.get)
            if near:
                rank[v] = rank[near[0]]
                anchored.add(v)
                changed = True
        if not changed:
            break
    return rank


def _columns(main: list[str], rank: dict[str, int], edges: list[dict], order: dict[str, int]) -> list[list[str]]:
    cols: list[list[str]] = [[] for _ in range(max(rank.values(), default=0) + 1)]
    for v in sorted(main, key=order.get):
        cols[rank[v]].append(v)
    adj: dict[str, set[str]] = {v: set() for v in main}
    for e in edges:
        if e["source"] in adj and e["target"] in adj and e["source"] != e["target"]:
            adj[e["source"]].add(e["target"])
            adj[e["target"]].add(e["source"])

    def sweep(r: int, ref: int) -> None:
        pos = {v: i for i, v in enumerate(cols[ref])}
        cur = {v: i for i, v in enumerate(cols[r])}

        def key(v: str) -> tuple:
            near = [pos[t] for t in adj[v] if t in pos]
            return (sum(near) / len(near) if near else float(cur[v]), cur[v])
        cols[r].sort(key=key)
    for _ in range(SWEEPS):
        for r in range(1, len(cols)):
            sweep(r, r - 1)
        for r in range(len(cols) - 2, -1, -1):
            sweep(r, r + 1)
    return cols


def _place(nodes: dict[str, dict], cols: list[list[str]], kids: dict[str, list[str]], with_leaves: bool) -> dict:
    boxes: dict[str, list[float]] = {}
    widths, heights = [], []
    for col in cols:
        w, h = 0.0, 0.0
        for v in col:
            w = max(w, _width(nodes[v]["name"], False))
            h += BOX_H + GAP_Y
            for k in kids.get(v, []) if with_leaves else []:
                w = max(w, LEAF_INDENT + _width(nodes[k]["name"], True))
                h += LEAF_H + GAP_Y / 2
        widths.append(w)
        heights.append(h)
    tallest = max(heights, default=0.0)
    x = MARGIN
    for col, w, h in zip(cols, widths, heights, strict=True):
        y = MARGIN + (tallest - h) / 2
        for v in col:
            boxes[v] = [x, y, _width(nodes[v]["name"], False), BOX_H]
            y += BOX_H + GAP_Y
            for k in kids.get(v, []) if with_leaves else []:
                boxes[k] = [x + LEAF_INDENT, y - GAP_Y / 2, _width(nodes[k]["name"], True), LEAF_H]
                y += LEAF_H + GAP_Y / 2
        x += w + COL_GAP
    return {"boxes": boxes, "col_right": {v: MARGIN + sum(widths[:i]) + i * COL_GAP + widths[i]
                                          for i, col in enumerate(cols) for v in col},
            "width": x - COL_GAP + COL_GAP * 0.9 + MARGIN, "height": tallest + 2 * MARGIN}


def _place_down(nodes: dict[str, dict], cols: list[list[str]], kids: dict[str, list[str]],
                with_leaves: bool) -> dict:
    """The same layers top to bottom: each entity with its leaves is one unit; a layer's units fill rows left to
    right, a new row when the next unit would pass DOWN_WIDTH; every row is centred."""
    def unit(v: str) -> tuple[float, float]:
        ks = kids.get(v, []) if with_leaves else []
        w = max([_width(nodes[v]["name"], False)] + [LEAF_INDENT + _width(nodes[k]["name"], True) for k in ks])
        return w, BOX_H + len(ks) * (LEAF_H + GAP_Y / 2)
    rows: list[list[tuple[str, float, float]]] = []
    for col in cols:
        row: list[tuple[str, float, float]] = []
        for v in col:
            w, h = unit(v)
            if row and MARGIN + sum(x[1] + UNIT_GAP for x in row) + w > DOWN_WIDTH - MARGIN:
                rows.append(row)
                row = []
            row.append((v, w, h))
        rows.append(row)
        rows.append([])                                   # a layer break
    widths = [sum(w for _, w, _ in r) + UNIT_GAP * (len(r) - 1) for r in rows if r]
    full = max(widths, default=0.0)
    boxes: dict[str, list[float]] = {}
    y = MARGIN + 18                                       # room for the arcs over the first row
    for i, r in enumerate(rows):
        if not r:
            continue
        x = MARGIN + (full - (sum(w for _, w, _ in r) + UNIT_GAP * (len(r) - 1))) / 2
        for v, w, _ in r:
            boxes[v] = [x, y, _width(nodes[v]["name"], False), BOX_H]
            ly = y + BOX_H + GAP_Y / 2
            for k in kids.get(v, []) if with_leaves else []:
                boxes[k] = [x + LEAF_INDENT, ly, _width(nodes[k]["name"], True), LEAF_H]
                ly += LEAF_H + GAP_Y / 2
            x += w + UNIT_GAP
        layer_ends = i + 1 < len(rows) and not rows[i + 1]
        y += max(h for _, _, h in r) + (LAYER_GAP if layer_ends else GAP_Y * 2)
    return {"boxes": boxes, "width": full + 2 * MARGIN + 30, "height": y - LAYER_GAP + MARGIN + 20}


def _down_path(e: dict, pl: dict, leaf_of: dict[str, str], k: int, n: int) -> tuple[str, list[str]] | None:
    """Edges of the narrow placement: down from a box's right end to the top of a lower box; up from a box's top to
    the right end of a higher box; an arc over the top within one row; leaves and self loops as across."""
    b = pl["boxes"]
    s, t = e["source"], e["target"]
    if s not in b or t not in b:
        return None
    if leaf_of.get(t) == s or s == t:
        return _edge_path(e, {**pl, "col_right": {}}, leaf_of, k, n)
    sx, sy, sw, sh = b[s]
    tx, ty, tw, th = b[t]
    off = (k - (n - 1) / 2) * 4.0
    if abs(sy - ty) < 1:
        p0, p3 = (sx + sw / 2 + off, sy), (tx + tw / 2 + off, ty)
        lift = 16 + min(abs(p3[0] - p0[0]) * 0.12, 18)
        return _bez(p0, (p0[0], sy - lift), (p3[0], ty - lift), p3)
    if sy < ty:
        p0, p3 = (sx + sw, sy + sh / 2 + off), (tx + tw / 2 + off, ty)
        return _bez(p0, (p0[0] + 24, p0[1]), (p3[0], p3[1] - (p3[1] - p0[1]) / 2), p3)
    p0, p3 = (sx + sw / 2 + off, sy), (tx + tw, ty + th / 2 + off)
    return _bez(p0, (p0[0], p0[1] - (p0[1] - p3[1]) / 2), (p3[0] + 24, p3[1]), p3)


def _bez(p0, p1, p2, p3) -> tuple[str, list[str]]:
    mid = [(p0[i] + 3 * p1[i] + 3 * p2[i] + p3[i]) / 8 for i in (0, 1)]
    d = "M{} {} C{} {} {} {} {} {}".format(*(_f(c) for p in (p0, p1, p2, p3) for c in p))
    return d, [_f(mid[0]), _f(mid[1])]


def _edge_path(e: dict, pl: dict, leaf_of: dict[str, str], k: int, n: int) -> tuple[str, list[str]] | None:
    b = pl["boxes"]
    s, t = e["source"], e["target"]
    if s not in b or t not in b:
        return None
    sx, sy, sw, sh = b[s]
    tx, ty, tw, th = b[t]
    off = (k - (n - 1) / 2) * 4.0
    if leaf_of.get(t) == s:
        x0, y0 = sx + 9 + off, sy + sh
        y1 = ty + th / 2
        return f"M{_f(x0)} {_f(y0)} V{_f(y1)} H{_f(tx)}", [_f(x0), _f((y0 + y1) / 2)]
    if s == t:
        x0 = sx + sw
        return _bez((x0, sy + 5), (x0 + 34, sy - 14), (x0 + 34, sy + sh + 14), (x0, sy + sh - 5))
    scx, tcx = sx + sw / 2, tx + tw / 2
    sy0, ty0 = sy + sh / 2 + off, ty + th / 2 + off
    if abs(scx - tcx) < 1 or pl["col_right"].get(s) == pl["col_right"].get(t):
        xr = pl["col_right"][s]
        bulge = 26 + min(COL_GAP * 0.55, abs(ty0 - sy0) * 0.25)
        return _bez((sx + sw, sy0), (xr + bulge, sy0), (xr + bulge, ty0), (tx + tw, ty0))
    if scx < tcx:
        p0, p3 = (sx + sw, sy0), (tx, ty0)
        dx = (p3[0] - p0[0]) / 2
        return _bez(p0, (p0[0] + dx, p0[1]), (p3[0] - dx, p3[1]), p3)
    p0, p3 = (sx, sy0), (tx + tw, ty0)
    dx = (p0[0] - p3[0]) / 2
    return _bez(p0, (p0[0] - dx, p0[1]), (p3[0] + dx, p3[1]), p3)


def layout(nodes: list[dict], edges: list[dict], leaves_shown: bool) -> dict:
    """Two placements, with and without leaves (``box`` / ``box_compact`` per node, ``path`` / ``path_compact`` and
    ``mid`` / ``mid_compact`` per edge), and which one the page opens with; up to DOWN_MAX_EDGES edges, the same
    two again for the narrow placement (``box_down`` / ``box_down_compact``, ``path_down`` ...)."""
    order = {n["id"]: i for i, n in enumerate(nodes)}
    byid = {n["id"]: n for n in nodes}
    leaf_of = _leaves(nodes, edges)
    main = [n["id"] for n in nodes if n["id"] not in leaf_of]
    kids: dict[str, list[str]] = {}
    for leaf in sorted(leaf_of, key=order.get):
        kids.setdefault(leaf_of[leaf], []).append(leaf)
    rank = _ranks(main, edges, order)
    cols = _columns(main, rank, edges, order)
    full, compact = _place(byid, cols, kids, True), _place(byid, cols, kids, False)
    down = len(edges) <= DOWN_MAX_EDGES
    dfull, dcompact = (_place_down(byid, cols, kids, True), _place_down(byid, cols, kids, False)) if down else ({}, {})
    for n in nodes:
        n["leaf_of"] = leaf_of.get(n["id"])
        n["column"] = rank.get(n["id"], rank.get(leaf_of.get(n["id"], ""), 0))
        n["box"] = [_f(v) for v in full["boxes"][n["id"]]]
        n["box_compact"] = [_f(v) for v in compact["boxes"][n["id"]]] if n["id"] in compact["boxes"] else None
        if down:
            n["box_down"] = [_f(v) for v in dfull["boxes"][n["id"]]]
            n["box_down_compact"] = ([_f(v) for v in dcompact["boxes"][n["id"]]] if n["id"] in dcompact["boxes"]
                                     else None)
    pairs: Counter[tuple] = Counter(tuple(sorted((e["source"], e["target"]))) for e in edges)
    seen: Counter[tuple] = Counter()
    for e in edges:
        pair = tuple(sorted((e["source"], e["target"])))
        k = seen[pair]
        seen[pair] += 1
        e["to_leaf"] = e["target"] in leaf_of
        p = _edge_path(e, full, leaf_of, k, pairs[pair])
        e["path"], e["mid"] = p
        pc = _edge_path(e, compact, leaf_of, k, pairs[pair])
        e["path_compact"], e["mid_compact"] = pc if pc else (None, None)
        if down:
            e["path_down"], e["mid_down"] = _down_path(e, dfull, leaf_of, k, pairs[pair])
            pd = _down_path(e, dcompact, leaf_of, k, pairs[pair])
            e["path_down_compact"], e["mid_down_compact"] = pd if pd else (None, None)
    return {"rule": LAYOUT_RULE, "leaves": len(leaf_of), "leaves_shown": leaves_shown,
            "leaf_types": dict(sorted(Counter(byid[v]["type"] or UNTYPED for v in leaf_of).items())),
            "size": [_f(full["width"]), _f(full["height"])],
            "size_compact": [_f(compact["width"]), _f(compact["height"])],
            **({"size_down": [_f(dfull["width"]), _f(dfull["height"])],
                "size_down_compact": [_f(dcompact["width"]), _f(dcompact["height"])]} if down else {})}


# ------------------------------------------------------------------------------------------ citations
def check_citations(edges: list[dict], cited: list[str] | None) -> list[dict]:
    """Each cited id with ``verified`` (it names at least one edge on the page, by edge_id or run_id/edge_id) and
    the edges it names, or ``unverified citation``."""
    out = []
    for raw in cited or []:
        cid = str(raw).strip()
        hits = sorted(e["uid"] for e in edges if cid in (e["edge_id"], e["uid"]))
        out.append({"id": cid, "status": "verified" if hits else "unverified citation", "edges": hits})
    return out


# ------------------------------------------------------------------------------------------ side by side
SIDE_RULE = ("an edge of one run is the same fact as an edge of another when they come from the same source file, "
             "have the same relationship, and their subject and object have the same name key and entity type (the "
             "question tools' rule)")

#: which documents a side-by-side view compares
SIDE_DOCUMENTS_RULE = ("side by side compares the documents every run has a graph of (the same file with the same "
                       "content); a run's other documents are left out of the view and listed")


def fact_key(e: dict) -> tuple:
    return (Path(e["source_file"]).name, Q.name_key(e["subject"]), e["subject_type"] or "", e["relationship"],
            Q.name_key(e["object"]), e["object_type"] or "")


def side_by_side(edges: list[dict], run_ids: list[str]) -> dict:
    """Which runs produced each fact; marks each edge with ``runset`` (the runs that have its fact)."""
    rows: dict[tuple, dict] = {}
    for e in edges:
        r = rows.setdefault(fact_key(e), {"subject": e["subject"], "relationship": e["relationship"],
                                          "object": e["object"], "source_file": Path(e["source_file"]).name,
                                          "edges": {}})
        r["edges"].setdefault(e["run_id"], []).append(e["uid"])
    for e in edges:
        have = sorted(rows[fact_key(e)]["edges"])
        e["runset"] = "all runs" if len(have) == len(run_ids) else "only " + " + ".join(have)
    facts = []
    for k in sorted(rows):
        r = rows[k]
        facts.append({**{x: r[x] for x in ("subject", "relationship", "object", "source_file")},
                      "present": [rid in r["edges"] for rid in run_ids],
                      "edges": {rid: sorted(v) for rid, v in sorted(r["edges"].items())}})
    sets = Counter("all runs" if all(f["present"]) else "only " + " + ".join(
        rid for rid, ok in zip(run_ids, f["present"], strict=True) if ok) for f in facts)
    return {"runs": run_ids, "rule": SIDE_RULE, "facts": facts, "facts_total": len(facts),
            "facts_by_runs": dict(sorted(sets.items()))}


# ------------------------------------------------------------------------------------------ the data block
def data_block(data: dict) -> str:
    """Canonical JSON of the view, safe inside a <script> element (``<``, ``>`` and ``&`` escaped)."""
    s = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return s.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")


def view_sha256(block: str) -> str:
    return hashlib.sha256(block.encode("utf-8")).hexdigest()


def summary_counts(nodes: list[dict], edges: list[dict]) -> dict:
    types = Counter((n["type"] or UNTYPED) for n in nodes)
    rels = Counter(e["relationship"] for e in edges)
    kinds = Counter(e["kind"] for e in edges)
    return {"nodes": len(nodes), "edges": len(edges), "entities": sum(n["members_total"] for n in nodes),
            "nodes_by_type": dict(sorted(types.items())), "edges_by_relationship": dict(sorted(rels.items())),
            "edges_by_kind": dict(sorted(kinds.items()))}


# ------------------------------------------------------------------------------------------ colours, summary, page
def _colours(keys: list[str], palette: tuple[str, ...]) -> dict[str, str]:
    return {k: palette[i % len(palette)] for i, k in enumerate(sorted(keys))}


def colours(data: dict) -> dict:
    """Line colours (by relationship, or by the runs that produced a fact when side by side) and node colours by
    entity type, both by sorted name."""
    field = "runset" if data.get("side_by_side") else "relationship"
    return {"line_field": field, "line": _colours(sorted({e[field] for e in data["edges"]}), PALETTE),
            "types": _colours(list(data["counts"]["nodes_by_type"]), TYPE_PALETTE)}


ASSISTANT_CALLS = "written by the chat assistant (its model calls are the host's, not counted here)"


def summary(d: dict) -> list[tuple[str, str]]:
    """The one-line strip: (label, value) pairs, all from the data. LLM calls count engine runs only."""
    c = d["counts"]
    engine = [r for r in d["runs"] if r["kind"] != "assistant-proposed"]
    walls = [r["wall_s"] for r in engine if r.get("wall_s") is not None]
    calls = [(r.get("cost_and_network") or {}).get("llm_calls") for r in engine]
    dets = [r["determinism"] for r in engine if r.get("determinism")]
    kinds = ", ".join(f"{v} {k}" for k, v in c["edges_by_kind"].items())
    degraded = (d.get("scope") or {}).get("degraded_documents") or []
    same = ("not checked" if not dets else
            "yes: the determinism check's two repeat runs of this request matched" if all(x.get("identical")
                                                                                         for x in dets)
            else "no: the determinism check's two repeat runs of this request differed")
    return [("documents", str(len({x["path"] for x in d["documents"]}))),
            ("entities", f"{c['entities']} in {c['nodes']} name groups"),
            ("edges", f"{c['edges']} ({kinds})" if c["edges"] else "0"),
            ("wall time", " + ".join(f"{w} s" for w in walls) + " (this machine)" if walls else "not recorded"),
            ("LLM calls by the engine", "0" if all(x == 0 for x in calls) else "not recorded") if engine
            else ("LLM calls", ASSISTANT_CALLS),
            ("same result twice", same)] + \
        ([("degraded documents", f"{len(degraded)}: a model did not load; output not reliable")] if degraded
         else []) + _refused(d)


def _refused(d: dict) -> list[tuple[str, str]]:
    k = (d.get("key") or {}).get("counts") or {}
    return [("refused correctly", f"{k['correctly_refused']} of {k['not_asserted']}")] if k.get("not_asserted") \
        else []


def render(data: dict) -> tuple[str, str]:
    """``(standalone page, view_sha256)``: the shell with the data block embedded."""
    block = data_block(data)
    sha = view_sha256(block)
    return shell.page(block, sha), sha


# ------------------------------------------------------------------------------------------ Mermaid preview
def _mq(s: str) -> str:
    return str(s).replace("\"", "#quot;").replace("\n", " ")


def mermaid(nodes: list[dict], edges: list[dict]) -> str | None:
    """A Mermaid flowchart of the view (node and edge order as on the page), or None above MERMAID_MAX_EDGES."""
    if len(edges) > MERMAID_MAX_EDGES:
        return None
    used = {e["source"] for e in edges} | {e["target"] for e in edges}
    lines = ["flowchart LR"]
    for n in nodes:
        if n["id"] in used:
            lines.append(f"  {n['id']}[\"{_mq(n['name'])} ({_mq(n['type'] or UNTYPED)})\"]")
    for e in edges:
        arrow = {"assistant-proposed": "-.->", "llm": "-.->"}.get(e["kind"], "-->")
        label = e["relationship"] + ("" if e["kind"] == "engine" else f" ({e['kind']})")
        lines.append(f"  {e['source']} {arrow}|\"{_mq(label)}\"| {e['target']}")
    return "\n".join(lines) + "\n"

