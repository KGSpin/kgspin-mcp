"""Getting documents in without a network: text the assistant hands over (add_document), HTML/PDF files converted
locally, and long documents worked section by section in assistant-proposed mode. All text here is invented."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from pathlib import Path

import pytest

from kgspin_mcp import assist as A
from kgspin_mcp import catalog as C
from kgspin_mcp import convert as CV
from kgspin_mcp.documents import DocumentsRefused, Limits, collect, safe_name
from kgspin_mcp.paths import PathPolicy
from kgspin_mcp.server import INSTRUCTIONS, ServerState, build_server

from .conftest import structured, view_of
from .test_server import ready

ACQ = ("Brindlewave Systems announced today that it has acquired Quillmoor Analytics, a maker of warehouse "
       "forecasting software, for an undisclosed sum.")

#: a synthetic inline-XBRL-shaped filing page (invented company and figures)
IXBRL = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xmlns:ix="http://www.xbrl.org/2013/inlineXBRL">
<head><title>Harbin Lane Tools 10-K</title><style>p { margin: 0 }</style>
<script>var tracking = "never in the text";</script></head>
<body>
<div style="display: none"><ix:header><ix:hidden><ix:nonNumeric name="dei:EntityRegistrantName">HIDDEN FACT
</ix:nonNumeric></ix:hidden><ix:resources><xbrli:context id="c1">CONTEXT TEXT</xbrli:context></ix:resources>
</ix:header></div>
<div><span style="font-weight:bold">PART I</span></div>
<div><span>Item&#160;1.</span><span> Business</span></div>
<p>Harbin&nbsp;Lane Tools &amp; Co. makes   precision
   drills. Revenue was <ix:nonFraction name="us-gaap:Revenues" contextRef="c1" unitRef="usd" decimals="-6"
   scale="6">412</ix:nonFraction> million, the company&#8217;s best year.</p>
<p hidden>A hidden paragraph.</p>
<div style="DISPLAY:NONE"><div>nested hidden</div> still hidden</div>
<table>
 <tr><td><p>Segment</p></td><td></td><td>2025</td><td>2024</td></tr>
 <tr><td>Drills</td><td>&#160;</td><td><ix:nonFraction name="x" contextRef="c1">300</ix:nonFraction></td>
 <td>280</td></tr>
</table>
<p>Item 1A. Risk Factors<br/>Supply of steel may tighten.</p>
<noscript>enable scripts</noscript>
</body></html>
"""
IXBRL_TEXT = ("PART I\n\nItem\xa01. Business\n\n".replace("\xa0", " ")
              + "Harbin Lane Tools & Co. makes precision drills. Revenue was 412 million, the company’s best "
                "year.\n\nSegment | 2025 | 2024\n\nDrills | 300 | 280\n\nItem 1A. Risk Factors\n\n"
                "Supply of steel may tighten.\n")


@pytest.fixture
def call(state, monkeypatch):
    monkeypatch.setattr(C, "pipeline_status", ready)
    mcp = build_server(state)

    def _call(tool: str, **args) -> dict:
        return structured(asyncio.run(mcp.call_tool(tool, args)))
    return _call


def _state(workdir: Path, limits: Limits) -> ServerState:
    from kgspin_mcp.catalog import Catalog, shipped_roots
    from kgspin_mcp.runs import RunStore
    policy = PathPolicy([workdir], workdir / "out", readonly_roots=shipped_roots())
    policy.output_dir.mkdir(exist_ok=True)
    return ServerState(policy=policy, catalog=Catalog(policy), store=RunStore(policy.output_dir), limits=limits,
                       allow_model_download=False)


# ------------------------------------------------------------------------------------------ A: add_document
def test_add_document_saves_text_readable_without_flags(call, state, fake_runner) -> None:
    text = ACQ + "\n\nQuillmoor Analytics will keep its offices in Leeds.\n"
    r = call("add_document", name="Brindlewave News.txt", text=text, source_url="https://example.com/news/1")
    assert r["status"] == "saved", r
    p = Path(r["path"])
    assert p.parent == state.policy.output_dir / "documents" and p.name == "brindlewave-news.txt"
    assert p.read_text(encoding="utf-8") == text
    assert r["bytes"] == len(text.encode()) and r["sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert r["sentences"] == 2 and r["source_url"] == "https://example.com/news/1"
    s = call("get_schema_slice", path=r["path"], bundle="financial")
    assert s["sentences"][0]["text"] == ACQ
    assert s["document"]["provenance"]["source_url"] == "https://example.com/news/1"
    assert "never fetched" in s["document"]["provenance"]["note"]
    x = call("extract", paths=[r["path"]], bundle="financial", pipeline="discovery_deep", wait_seconds=60)
    assert x["status"] == "complete", x
    m = json.loads((state.store.dir(x["run_id"]) / "run.json").read_text())
    assert m["documents"][0]["provenance"]["source_url"] == "https://example.com/news/1"
    v = call("render_view", run_id=x["run_id"])
    assert view_of(v)["documents"][0]["provenance"]["how"] == "add_document"
    page = Path(v["path"]).read_text(encoding="utf-8")
    assert "where it came from" in page and not re.search(r"(?:src|href)\s*=\s*[\"']?https?:", page)


def test_add_document_same_text_is_idempotent_different_text_refused(call) -> None:
    a = call("add_document", name="memo", text=ACQ)
    assert a["status"] == "saved"
    assert call("add_document", name="memo", text=ACQ)["status"] == "unchanged"
    r = call("add_document", name="memo", text=ACQ + " More.")
    assert "already saved" in r["error"] and "replace=true" in r["error"]
    assert Path(a["path"]).read_text(encoding="utf-8") == ACQ
    b = call("add_document", name="memo", text=ACQ + " More.", replace=True)
    assert b["status"] == "replaced" and Path(b["path"]).read_text(encoding="utf-8") == ACQ + " More."


@pytest.mark.parametrize("name", ["../escape", "a/b", "a\\b", ".hidden", "gold-set", "my_holdout", "sealed", "", "..",
                                  "node_modules", "!!!"])
def test_unsafe_names_refused(name: str) -> None:
    with pytest.raises(DocumentsRefused):
        safe_name(name)


def test_safe_name_slug() -> None:
    assert safe_name("Acme 10-K 2025.txt") == "acme-10-k-2025"
    assert safe_name("Goldfinch notes") == "goldfinch-notes"      # whole words only, as the folder rule


def test_add_document_in_parts(call, state) -> None:
    parts = [ACQ + "\n\n", "Quillmoor Analytics will keep its offices in Leeds.\n\n", "Brindlewave Systems grew.\n"]
    r = call("add_document", name="long", text=parts[0], part=1, final=False)
    assert r["status"] == "pending" and r["parts_received"] == 1
    target = state.policy.output_dir / "documents" / "long.txt"
    assert not target.exists()
    assert "error" in call("get_schema_slice", path=str(target), bundle="financial")
    pending = state.policy.output_dir / "documents" / ".pending" / "long.txt"
    assert "hidden folder" in call("get_schema_slice", path=str(pending), bundle="financial")["error"]
    assert "next is part=2" in call("add_document", name="long", text="x", part=3, final=False)["error"]
    assert call("add_document", name="long", text=parts[1], part=2, final=False)["status"] == "pending"
    # a retried call with the same part is not added twice
    assert call("add_document", name="long", text=parts[1], part=2, final=False)["status"] == "unchanged"
    done = call("add_document", name="long", text=parts[2], part=3, final=True)
    whole = "".join(parts)
    assert done["status"] == "saved" and done["parts"] == 3
    assert done["sha256"] == hashlib.sha256(whole.encode()).hexdigest() and target.read_text() == whole
    assert not pending.exists()
    assert "no part 1" in call("add_document", name="long", text="x", part=2)["error"]


def test_add_document_enforces_the_file_cap(workdir) -> None:
    mcp = build_server(_state(workdir, Limits(max_file_bytes=100)))

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    assert "per-file cap" in call("add_document", name="big", text="x" * 101)["error"]
    assert call("add_document", name="p", text="x" * 60, final=False)["status"] == "pending"
    assert "per-file cap" in call("add_document", name="p", text="x" * 60, part=2)["error"]


def test_the_server_has_no_network_code() -> None:
    src = Path(CV.__file__).parent
    for f in src.rglob("*.py"):
        code = f.read_text(encoding="utf-8")
        for mod in ("urllib", "http.client", "socket", "requests", "httpx", "aiohttp", "ftplib", "webbrowser"):
            assert not re.search(rf"^\s*(?:import|from)\s+{re.escape(mod)}\b", code, re.M), (f.name, mod)


# ------------------------------------------------------------------------------------------ B: HTML / PDF
def test_html_conversion_rule_on_an_inline_xbrl_page() -> None:
    assert CV.html_to_text(IXBRL.encode()) == IXBRL_TEXT


def test_html_conversion_is_deterministic() -> None:
    data = IXBRL.encode()
    assert CV.html_to_text(data) == CV.html_to_text(bytes(data))
    assert CV.html_to_text("<p>caf\xe9</p>".encode("latin-1")) == "caf\xe9\n"           # not UTF-8: Latin-1
    assert CV.html_to_text(b'<meta charset="cp1252"><p>\x93q\x94</p>') == "“q”\n"


def test_html_file_is_converted_once_with_provenance(tmp_path: Path) -> None:
    pol = PathPolicy([tmp_path], tmp_path / "out")
    src = tmp_path / "filings" / "harbin-10k.htm"
    src.parent.mkdir()
    src.write_text(IXBRL, encoding="utf-8")
    docs, notes = collect([str(src)], pol, Limits())
    d = docs[0]
    assert d.label == "harbin-10k" and d.path.parent == pol.output_dir / "documents" and not notes
    assert d.path.read_text(encoding="utf-8") == IXBRL_TEXT
    p = d.provenance
    assert p["how"] == "converted" and p["original_path"] == str(src.resolve())
    assert p["original_sha256"] == hashlib.sha256(IXBRL.encode()).hexdigest()
    assert p["converter"]["name"].startswith("kgspin-mcp html text") and "offsets" in p["note"]
    mtime = d.path.stat().st_mtime_ns
    again, _ = collect(["filings"], pol, Limits())                    # folder walks read HTML too
    assert again[0].path == d.path and again[0].sha256 == d.sha256 and d.path.stat().st_mtime_ns == mtime
    # the converted text named directly is the same document, with its provenance
    both, _ = collect([str(src), str(d.path)], pol, Limits())
    assert len(both) == 1 and both[0].provenance["how"] == "converted"


def test_walks_skip_the_output_folder_except_documents(tmp_path: Path) -> None:
    pol = PathPolicy([tmp_path], tmp_path / "out")
    (tmp_path / "out" / "reports").mkdir(parents=True)
    (tmp_path / "out" / "reports" / "report-1.html").write_text("<p>a report</p>")
    (tmp_path / "out" / "documents").mkdir()
    (tmp_path / "out" / "documents" / "kept.txt").write_text("Kept text.")
    (tmp_path / "a.txt").write_text("A text.")
    docs, _ = collect(["."], pol, Limits(), recursive=True)
    assert sorted(x.path.name for x in docs) == ["a.txt", "kept.txt"]


def test_converted_text_is_capped_and_a_wrong_provenance_is_dropped(tmp_path: Path) -> None:
    pol = PathPolicy([tmp_path], tmp_path / "out")
    (tmp_path / "big.html").write_text("<p>" + "word " * 100 + "</p>")
    docs, notes = collect(["big.html", "big.html"], pol, Limits(max_file_bytes=10_000))
    assert len(docs) == 1
    with pytest.raises(DocumentsRefused, match="per-file cap"):
        collect(["big.html"], PathPolicy([tmp_path], tmp_path / "out2"), Limits(max_file_bytes=50))
    # a converted text edited by hand no longer matches its record: no provenance is shown
    docs[0].path.write_text("edited", encoding="utf-8")
    d, _ = collect([str(docs[0].path)], pol, Limits())
    assert d[0].provenance is None


def test_extract_and_slice_over_an_html_path(call, workdir, state, fake_runner) -> None:
    (workdir / "harbin.html").write_text(IXBRL, encoding="utf-8")
    x = call("extract", paths=["harbin.html"], bundle="financial", pipeline="discovery_deep", wait_seconds=60)
    assert x["status"] == "complete", x
    m = json.loads((state.store.dir(x["run_id"]) / "run.json").read_text())
    assert m["documents"][0]["label"] == "harbin" and m["documents"][0]["provenance"]["how"] == "converted"
    assert x["documents"][0]["provenance"]["converter"]["name"].startswith("kgspin-mcp html text")
    s = call("get_schema_slice", path="harbin.html", bundle="financial", max_sentences=2)
    assert s["sentences"][0]["text"] == "PART I" and s["document"]["provenance"]["how"] == "converted"
    v = call("render_view", run_id=x["run_id"])
    assert view_of(v)["documents"][0]["provenance"]["original_path"] == str((workdir / "harbin.html").resolve())


@pytest.mark.skipif(CV.pdf_library() is not None, reason="the optional PDF library is installed")
def test_pdf_without_the_extra_names_it(tmp_path: Path) -> None:
    pol = PathPolicy([tmp_path], tmp_path / "out")
    (tmp_path / "r.pdf").write_bytes(b"%PDF-1.7\n")
    with pytest.raises(DocumentsRefused, match=re.escape('kgspin-mcp[pdf]')):
        collect(["r.pdf"], pol, Limits())


def test_pyproject_declares_the_pdf_extra() -> None:
    import tomllib
    meta = tomllib.loads((Path(CV.__file__).parents[2] / "pyproject.toml").read_text())
    assert any(x.startswith("pypdf") for x in meta["project"]["optional-dependencies"]["pdf"])


# ------------------------------------------------------------------------------------------ C: long documents
@pytest.fixture(scope="module")
def bundle():
    import kgspin_blueprint as bp
    b = bp.example_bundle("financial")
    return C.Catalog(PathPolicy([b.parent], b.parent / ".o", readonly_roots=C.shipped_roots())).view(b)


FILING = """PART I

Item 1. Business

{body1}

Item 1. | Business | 3

ITEM 1A. RISK FACTORS

{body2}

# Notes

RESULTS OF OPERATIONS

{body3}
"""


def test_outline_finds_sections_with_sentence_ranges(bundle) -> None:
    text = FILING.format(body1="We make drills. We sell them.", body2="Steel may cost more.",
                         body3="Sales rose. Costs fell. Margins grew.")
    o = A.outline(bundle, text)
    heads = [(h["heading"], h["kind"]) for h in o["sections"]]
    assert heads == [("PART I", "part"), ("Item 1. Business", "item"), ("ITEM 1A. RISK FACTORS", "item"),
                     ("# Notes", "markdown"), ("RESULTS OF OPERATIONS", "all_caps")]
    secs = o["sections"]
    for a, b in zip(secs, secs[1:], strict=False):
        assert a["end_sentence"] == b["start_sentence"] - 1
    assert secs[-1]["end_sentence"] == o["sentences_total"]
    sents = A._sentences(bundle, text)
    last = secs[-1]
    assert text[sents[last["start_sentence"] - 1][0]:].startswith("RESULTS OF OPERATIONS")
    assert A.outline(bundle, "plain words. no headings.")["note"].startswith("no heading")


def test_slice_has_a_size_cap_a_cursor_and_a_range(bundle) -> None:
    sentence = "Acme Widgets sold " + "many " * 190 + "parts."                 # about 1,000 characters
    text = " ".join([sentence] * 60)
    s = A.schema_slice(bundle, Path("b"), Path("d"), text, 1, 40)
    assert sum(len(x["text"]) for x in s["sentences"]) <= A.MAX_SLICE_CHARS and len(s["sentences"]) < 40
    nxt = s["next_start_sentence"]
    assert nxt == len(s["sentences"]) + 1
    t = A.schema_slice(bundle, Path("b"), Path("d"), text, nxt, 40)
    assert t["sentences"][0]["n"] == nxt
    r = A.schema_slice(bundle, Path("b"), Path("d"), text, 3, 40, end_sentence=5)
    assert [x["n"] for x in r["sentences"]] == [3, 4, 5] and r["next_start_sentence"] is None
    huge = A.schema_slice(bundle, Path("b"), Path("d"), "word " * 5000 + "end.", 1, 5)
    row = huge["sentences"][0]
    assert len(row["text"]) == A.MAX_SLICE_CHARS and "text_truncated" in row and row["char_end"] > A.MAX_SLICE_CHARS


def _long_filing(words: int = 100_000) -> tuple[str, int]:
    """An invented filing of about ``words`` words, four sections, one acquisition sentence in the first and last."""
    filler = "The segment reported steady demand for drills and saws across its regional markets this year. "
    per = len(filler.split())
    n = words // per // 4
    first = ACQ + " " + filler * n
    last = filler * n + "Tarnfield Robotics announced that it has acquired Velloran Freight Software."
    text = FILING.format(body1=first, body2=filler * n, body3=filler * n + "\n\nITEM 7. MANAGEMENT\n\n" + last)
    return text, len(text.split())


def test_a_100k_word_document_section_by_section(call, state, workdir, fake_runner) -> None:
    text, n_words = _long_filing()
    assert n_words > 95_000
    pieces = [text[i:i + 150_000] for i in range(0, len(text), 150_000)]
    for i, piece in enumerate(pieces, 1):
        r = call("add_document", name="harbin-annual", text=piece, part=i, final=i == len(pieces))
    assert r["status"] == "saved" and r["sha256"] == hashlib.sha256(text.encode()).hexdigest(), r
    path = r["path"]
    o = call("document_outline", path=path, bundle="financial")
    assert o["sentences_total"] == r["sentences"] > 4000
    first, last = o["sections"][1], o["sections"][-1]
    assert first["heading"] == "Item 1. Business" and last["heading"] == "ITEM 7. MANAGEMENT"
    s1 = call("get_schema_slice", path=path, bundle="financial", start_sentence=first["start_sentence"],
              end_sentence=first["end_sentence"], max_sentences=3)
    assert len(json.dumps(s1)) < 60_000 and s1["next_start_sentence"] == first["start_sentence"] + 3
    ent = [{"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems announced"},
           {"name": "Quillmoor Analytics", "type": "COMPANY", "quote": "acquired Quillmoor Analytics"}]
    rel = [{"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics",
            "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"}]
    a = call("check_proposals", path=path, bundle="financial", entities=ent, relationships=rel,
             text_digest=s1["document"]["text_digest"])
    assert a["relationships"]["counts"]["quote_checked"] == 1, a
    # a later section, in another call: it adds to the same assistant-proposed result
    rel2 = [{"subject": "Tarnfield Robotics", "relationship": "acquired", "object": "Velloran Freight Software",
             "subject_type": "COMPANY", "object_type": "COMPANY",
             "quote": "Tarnfield Robotics announced that it has acquired Velloran Freight Software"}]
    ent2 = [{"name": "Tarnfield Robotics", "type": "COMPANY", "quote": "Tarnfield Robotics announced"},
            {"name": "Velloran Freight Software", "type": "COMPANY", "quote": "acquired Velloran Freight Software"}]
    b = call("check_proposals", path=path, bundle="financial", entities=ent2, relationships=rel2)
    assert b["run_id"] == a["run_id"]
    assert b["relationships"]["counts"] == {"quote_checked": 1, "refused": 0}
    assert b["document_total"]["relationships"]["quote_checked"] == 2
    again = call("check_proposals", path=path, bundle="financial", entities=ent2, relationships=rel2)  # idempotent
    assert again["document_total"] == b["document_total"]
    g1 = json.loads(Path(b["saved"]).read_text())["content_sha256"]
    assert json.loads(Path(again["saved"]).read_text())["content_sha256"] == g1
    assert call("list_edges", run_id=a["run_id"])["total"] == 2
    assert len([x for x in call("list_runs")["runs"] if x["kind"] == "assistant-proposed"]) == 1
    # an engine run of the same document, side by side with the assistant-proposed result
    x = call("extract", paths=[path], bundle="financial", pipeline="discovery_deep", wait_seconds=60)
    v = call("render_view", compare_runs=[x["run_id"], a["run_id"]])
    assert "error" not in v, v
    assert set(view_of(v)["side_by_side"]["runs"]) == {x["run_id"], a["run_id"]}
    fresh = call("check_proposals", path=path, bundle="financial", relationships=rel2, start_over=True)
    assert fresh["document_total"]["proposals_held"] == {"entities": 0, "relationships": 1}


def test_a_later_entity_completes_an_earlier_relationship(call) -> None:
    doc = "documents/brindlewave-acquisition.txt"
    rel = [{"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics",
            "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"}]
    r = call("check_proposals", path=doc, bundle="financial", relationships=rel)
    assert r["relationships"]["refused"][0]["reason"] == "endpoint_unknown"
    r = call("check_proposals", path=doc, bundle="financial", entities=[
        {"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems announced"},
        {"name": "Quillmoor Analytics", "type": "COMPANY", "quote": "acquired Quillmoor Analytics"}])
    assert r["document_total"]["relationships"] == {"quote_checked": 1, "refused": 0}
    assert r["relationships"]["counts"] == {"quote_checked": 0, "refused": 0}          # none sent in this call


# ------------------------------------------------------------------------------------------ D: telling the model
def test_server_info_and_instructions_describe_the_flow(call, state) -> None:
    info = call("server_info")
    assert {"add_document", "document_outline"} <= set(info["tools"])
    assert info["network"].startswith("none")
    assert info["documents_folder"]["path"] == str(state.policy.output_dir / "documents")
    flow = " ".join(info["normal_user_flow"])
    assert "add_document" in flow and "compare_runs" in flow and "section by section" in flow
    assert any("slow" in x for x in info["limits_in_practice"])
    assert any("filtered views" in x for x in info["limits_in_practice"])
    assert "pdf" in info["reads"] and "html" in info["reads"]
    text = " ".join(INSTRUCTIONS.split())
    assert "itself makes no network call" in text and "--allow-model-download" in text
    assert "add_document" in text and "document_outline" in text
    tools = {t.name: t.description for t in asyncio.run(build_server(state).list_tools())}
    assert "cannot fetch" in tools["add_document"] and "HTML" in tools["extract"]
    assert "document_outline" in tools["get_schema_slice"]
    assert f"{A.MAX_SLICE_CHARS:,}" in tools["get_schema_slice"]
