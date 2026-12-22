"""Exporting a view's graph for other tools: GraphML (nodes = name groups, edges = relationships) and a CSV edge
list with each edge's sentence and span. Same order as the report page, so the same runs give the same files.

Both are made safe for the programs that open them: GraphML text outside the XML 1.0 character range (form feed,
vertical tab and other control characters) is replaced by U+FFFD; a CSV cell starting with ``=``, ``+``, ``-``,
``@``, a tab or a carriage return gets a leading apostrophe, so a spreadsheet shows it as text, never as a formula.
Document intake is not changed: this applies to the exported files only."""

from __future__ import annotations

import csv
import io
import json
import re
from xml.sax.saxutils import escape as _escape
from xml.sax.saxutils import quoteattr as _quoteattr

CSV_COLUMNS = ("run_id", "edge_id", "result_kind", "subject", "subject_type", "relationship", "object",
               "object_type", "source_file", "char_start", "char_end", "sentence", "confidence")
NODE_KEYS = (("name", "string"), ("type", "string"), ("grouped_by", "string"), ("members", "int"),
             ("files", "string"))
EDGE_KEYS = (("edge_id", "string"), ("run_id", "string"), ("relationship", "string"), ("result_kind", "string"),
             ("source_file", "string"), ("char_start", "int"), ("char_end", "int"), ("sentence", "string"))


_NOT_XML = re.compile("[^\u0009\u000a\u000d\u0020-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def xml_safe(text: str) -> str:
    return _NOT_XML.sub("\ufffd", text)


def escape(text: str) -> str:
    return _escape(xml_safe(text))


def quoteattr(text: str) -> str:
    return _quoteattr(xml_safe(text))


def cell(value) -> str:
    """A CSV cell a spreadsheet shows as text."""
    s = "" if value is None else str(value)
    return "'" + s if s.startswith(FORMULA_START) else s


def csv_text(edges: list[dict]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_COLUMNS)
    for e in edges:
        conf = e["trace"].get("confidence")
        w.writerow([cell(v) for v in (
            e["run_id"], e["edge_id"], e["kind"], e["subject"], e["subject_type"], e["relationship"], e["object"],
            e["object_type"], e["source_file"], e["char_start"], e["char_end"], e["sentence"],
            None if conf is None else json.dumps(conf))])
    return buf.getvalue()


def graphml_text(nodes: list[dict], edges: list[dict]) -> str:
    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<graphml xmlns="http://graphml.graphdrawing.org/xmlns">']
    for k, t in NODE_KEYS:
        out.append(f'  <key id="n_{k}" for="node" attr.name="{k}" attr.type="{t}"/>')
    for k, t in EDGE_KEYS:
        out.append(f'  <key id="e_{k}" for="edge" attr.name="{k}" attr.type="{t}"/>')
    out.append('  <graph id="kgspin" edgedefault="directed">')
    for n in nodes:
        vals = {"name": n["name"], "type": n["type"] or "", "grouped_by": n["grouped_by"],
                "members": n["members_total"], "files": "; ".join(n["files"])}
        out.append(f"    <node id={quoteattr(n['id'])}>"
                   + "".join(f'<data key="n_{k}">{escape(str(vals[k]))}</data>' for k, _ in NODE_KEYS) + "</node>")
    for i, e in enumerate(edges):
        vals = {"edge_id": e["edge_id"], "run_id": e["run_id"], "relationship": e["relationship"],
                "result_kind": e["kind"], "source_file": e["source_file"], "char_start": e["char_start"],
                "char_end": e["char_end"], "sentence": e["sentence"]}
        out.append(f"    <edge id=\"e{i + 1}\" source={quoteattr(e['source'])} target={quoteattr(e['target'])}>"
                   + "".join(f'<data key="e_{k}">{escape(str(vals[k]))}</data>' for k, _ in EDGE_KEYS
                             if vals[k] is not None) + "</edge>")
    out += ["  </graph>", "</graphml>", ""]
    return "\n".join(out)
