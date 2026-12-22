"""Comparing a run's edges with an answer key the user wrote.

Key file format: a UTF-8 JSON file holding one list; each item is one entry::

    [{"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics",
      "source_file": "brindlewave-acquisition.txt",            # optional
      "sentence": "Brindlewave Systems ... acquired ...",       # optional
      "subject_type": "COMPANY", "object_type": "COMPANY"},     # optional
     {"subject": "Pennick and Rowe Controls", "relationship": "divested", "object": "sensing division",
      "status": "not_asserted", "reason": "denied",
      "source_file": "pennick-rowe-denial.txt", "sentence": "Pennick and Rowe Controls ... denied that ..."}]

``status`` is ``asserted`` (the default: the documents state this fact) or ``not_asserted`` (a sentence mentions
it but does not state it: denied, rumoured, called off, a plan with no buyer...); a not-asserted entry needs a short
``reason`` and should carry ``source_file`` and ``sentence``. Its ``object`` may be a phrase as the sentence words
it ("the flow-meter business"). ``reason`` is shown, never matched.

Matching. Every entry: the relationship names are equal; when ``source_file`` is given it equals the file name of
the edge's source file; for a relationship the run's bundle declares undirected, subject and object may be swapped;
the subject is equal by the question tools' name key (Unicode NFKC, case folded, spaces trimmed and collapsed) and
by type when the key gives one. Then the object: equal by name key (and type, when given). A *not-asserted* entry
with a ``sentence`` also matches an edge whose object is named otherwise when (a) the edge's evidence span lies
inside the span of the entry's sentence in the document (the sentence found with runs of whitespace compared as one
space), or, when the edge has no span or the sentence is not found in the document, the entry's sentence (whitespace
normalised) is contained in the edge's evidence sentence or equal to it; and (b) the edge matches no *asserted*
entry of the key. So a true fact read from the same sentence and listed as asserted is never counted against the
key, and a short evidence quote never matches a long key sentence by containment alone.

Scope: only the entries of the documents compared are scored. An entry whose ``source_file`` names a document
that is not among them is *left out* (listed, counted in no outcome); an entry with no ``source_file`` is scored
against every document compared.

Outcomes: an asserted entry is *found* (some edge matches) or *missed* (none: a false negative); a not-asserted
entry is a *false positive* (some edge matches) or *correctly refused* (none). An edge that matches no entry is
*not in key*: the key does not list it, which is not a claim that it is wrong.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path

from kgspin_mcp.questions import name_key

KEY_FIELDS = ("subject", "relationship", "object")
OPTIONAL_FIELDS = ("status", "reason", "source_file", "sentence", "subject_type", "object_type")
STATUSES = ("asserted", "not_asserted")
RULE = ("relationship by exact name; a source_file given in the key must equal the edge's source file name; subject "
        "and object may swap only for a relationship the run's bundle declares undirected; subject by the question "
        "tools' name key (NFKC, case folded, spaces trimmed and collapsed) and by type when given; object likewise. "
        "A not_asserted entry with a sentence also matches an edge whose object is named otherwise when the edge's "
        "evidence span lies inside that sentence's span in the document (or, with no span or the sentence not found "
        "there, the key sentence, whitespace normalised, is contained in the edge's sentence or equals it) and the "
        "edge matches no asserted entry of the key. An asserted entry's sentence is shown, not matched. Only the "
        "entries of the documents compared are scored: an entry whose source_file names another document is left "
        "out; an entry with no source_file is scored against every document compared.")
NOT_IN_KEY_NOTE = "\"Not in key\" means only that the key does not list the edge; it is not a claim that it is wrong."
OUTCOMES = ("found", "missed", "false_positive", "correctly_refused")
MAX_LISTED = 200


def load_key(text: str) -> list[dict]:
    """The key's entries, each with its ``status``; ``ValueError`` naming the first bad item."""
    try:
        items = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"the key is not JSON: {exc}") from None
    if not isinstance(items, list):
        raise ValueError("the key must be a JSON list of facts: [{subject, relationship, object, ...}]")
    out = []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ValueError(f"key item {i}: not an object")
        bad = [k for k in KEY_FIELDS if not isinstance(it.get(k), str) or not it[k].strip()]
        if bad:
            raise ValueError(f"key item {i}: {bad[0]} is required (a non-empty string)")
        extra = sorted(set(it) - set(KEY_FIELDS) - set(OPTIONAL_FIELDS))
        if extra:
            raise ValueError(f"key item {i}: unknown field {extra[0]!r}; fields: "
                             + ", ".join(KEY_FIELDS + OPTIONAL_FIELDS))
        fact = {k: it[k].strip() for k in KEY_FIELDS + OPTIONAL_FIELDS
                if isinstance(it.get(k), str) and it[k].strip()}
        fact.setdefault("status", "asserted")
        if fact["status"] not in STATUSES:
            raise ValueError(f"key item {i}: status must be one of {', '.join(STATUSES)}, not {it['status']!r}")
        if fact["status"] == "not_asserted" and "reason" not in fact:
            raise ValueError(f"key item {i}: a not_asserted entry needs a short reason (e.g. denied, rumour, "
                             "called off)")
        out.append(fact)
    return out


def _space(s: str) -> str:
    return " ".join(s.split())


def contains_sentence(edge_sentence: str, key_sentence: str) -> bool:
    """The key sentence, whitespace normalised, is contained in the edge's evidence sentence or equal to it."""
    k = _space(key_sentence)
    return bool(k) and k in _space(edge_sentence)


def sentence_spans(text: str, sentence: str) -> list[tuple[int, int]]:
    """Where ``sentence`` occurs in ``text``, runs of whitespace compared as one space."""
    words = sentence.split()
    if not words:
        return []
    pattern = re.compile(r"\s+".join(re.escape(w) for w in words))
    return [(m.start(), m.end()) for m in pattern.finditer(text)]


def _end(fact: dict, edge: dict, f_side: str, e_side: str) -> bool:
    return (name_key(fact[f_side]) == name_key(edge[e_side])
            and fact.get(f"{f_side}_type", edge[f"{e_side}_type"]) == edge[f"{e_side}_type"])


def _same_place(fact: dict, edge: dict, text: str | None) -> bool:
    start, end = edge.get("char_start"), edge.get("char_end")
    if isinstance(start, int) and isinstance(end, int) and text is not None:
        spans = sentence_spans(text, fact["sentence"])
        if spans:
            return any(a <= start and end <= b for a, b in spans)
    return contains_sentence(edge.get("sentence") or "", fact["sentence"])


def _base(fact: dict, edge: dict, undirected: bool) -> list[bool]:
    """For each orientation the entry can take on the edge (False = as written, True = swapped), whether the
    relationship, file and subject agree."""
    if fact["relationship"] != edge["relationship"]:
        return []
    if "source_file" in fact and fact["source_file"] != Path(edge["source_file"]).name:
        return []
    return [swap for swap in ((False, True) if undirected else (False,))
            if _end(fact, edge, "subject", "object" if swap else "subject")]


def matches(fact: dict, edge: dict, undirected: bool, text: str | None = None,
            asserted: list[dict] | None = None) -> bool:
    """Whether ``fact`` matches ``edge`` (see the module text). ``text``: the edge's document, for the span rule;
    ``asserted``: the key's asserted entries, which a not-asserted entry's sentence rule defers to."""
    swaps = _base(fact, edge, undirected)
    if any(_end(fact, edge, "object", "subject" if swap else "object") for swap in swaps):
        return True
    if not swaps or fact["status"] != "not_asserted" or "sentence" not in fact:
        return False
    if any(matches(a, edge, undirected) for a in asserted or []):
        return False
    return _same_place(fact, edge, text)


def _by_kind(rows: list[dict]) -> tuple[int, int]:
    """(entries some engine or LLM edge matched, entries only assistant-proposed edges matched)."""
    return (sum(1 for r in rows if set(r["matched_kinds"]) & {"engine", "llm"}),
            sum(1 for r in rows if r["matched_kinds"] == ["assistant-proposed"]))


def compare(facts: list[dict], edges: list[dict], undirected: Callable[[dict], bool],
            text_of: Callable[[str], str | None] = lambda path: None, files: set[str] | None = None) -> dict:
    """``edges``: view edges (``uid``, ``subject``, ``subject_type``, ``relationship``, ``object``,
    ``object_type``, ``source_file``, ``char_start``, ``char_end``, ``sentence``, ``kind``); ``text_of``: a source
    file's text (read once per file by the caller), for the span rule; ``files``: the file names of the documents
    compared (None: every entry is scored). An entry whose ``source_file`` is not one of them is left out."""
    res: dict[str, list] = {k: [] for k in OUTCOMES}
    left_out = [{"index": i, "fact": f} for i, f in enumerate(facts)
                if files is not None and "source_file" in f and f["source_file"] not in files]
    out_idx = {x["index"] for x in left_out}
    scored = [(i, f) for i, f in enumerate(facts) if i not in out_idx]
    asserted_entries = [f for _, f in scored if f["status"] == "asserted"]
    used = set()
    for i, f in scored:
        hits = [e for e in edges if matches(f, e, undirected(e), text_of(e["source_file"]), asserted_entries)]
        asserted = f["status"] == "asserted"
        if hits:
            used.update(e["uid"] for e in hits)
            res["found" if asserted else "false_positive"].append(
                {"index": i, "fact": f, "matched": sorted(e["uid"] for e in hits),
                 "matched_kinds": sorted({e["kind"] for e in hits}),
                 "edge_sentences": sorted({e.get("sentence") or "" for e in hits})})
        else:
            res["missed" if asserted else "correctly_refused"].append({"index": i, "fact": f})
    nik = [{k: e[k] for k in ("uid", "subject", "relationship", "object", "source_file", "kind")}
           for e in edges if e["uid"] not in used]
    n_asserted = len(asserted_entries)
    fe, fa = _by_kind(res["found"])
    pe, pa = _by_kind(res["false_positive"])
    counts = {"key_facts": len(scored), "asserted": n_asserted, "not_asserted": len(scored) - n_asserted,
              "left_out": len(left_out),
              **{k: len(v) for k, v in res.items()}, "edges": len(edges), "not_in_key": len(nik),
              "found_by_engine": fe, "found_only_by_assistant": fa,
              "false_positive_by_engine": pe, "false_positive_only_by_assistant": pa}
    return {"rule": RULE, "not_in_key_note": NOT_IN_KEY_NOTE, "counts": counts, **res, "not_in_key": nik,
            "left_out": left_out}


def edge_status(result: dict) -> dict[str, str]:
    """``uid -> "found" | "false positive" | "not in the key"`` for every edge compared. An edge matching both an
    asserted and a not-asserted entry is marked a false positive (the key contradicts itself there; both entries
    list it)."""
    out = {u: "found" for f in result["found"] for u in f["matched"]}
    out.update({u: "false positive" for f in result["false_positive"] for u in f["matched"]})
    out.update({x["uid"]: "not in the key" for x in result["not_in_key"]})
    return out
