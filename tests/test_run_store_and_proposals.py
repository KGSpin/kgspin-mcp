"""The run store and the proposal checker: a planted or pre-made output folder is never trusted, ordinary words
never crash the checker, data folders are never read as documents, verdicts and saved files do not depend on call
order, names and quotes are compared as stated, invisible characters are replaced, the PDF timer cannot be
swallowed, the runtime audit catches file access, and no result shows an install path. Each test is written
against the tools' behaviour."""

from __future__ import annotations

import asyncio
import itertools
import json
import os
import re
import stat
import sys
import time
from pathlib import Path

import pytest
from mcp.types import CallToolResult

from kgspin_mcp import assist as A
from kgspin_mcp import cli
from kgspin_mcp import convert as CV
from kgspin_mcp import graph as G
from kgspin_mcp.server import build_server

from .conftest import AUDIT, structured
from .test_file_safety_and_limits import _Page, _stub_pdf


def start(argv: list[str]):
    """A server as ``kgspin-mcp <argv>`` starts it, and a function to call its tools."""
    state = cli.make_state(cli.parse_args(argv))
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    return state, mcp, call


def ent(name: str, quote: str | None = None, type_: str = "COMPANY") -> dict:
    return {"name": name, "type": type_, "quote": quote or name}


def rel(s: str, p: str, o: str, quote: str, **k) -> dict:
    return {"subject": s, "relationship": p, "object": o, "quote": quote, **k}


# ======================================================================================= the output folder
def test_a_premade_output_folder_is_refused_naming_the_fix(tmp_path: Path) -> None:
    """A .kgspin-mcp-out that came with the folder (a clone, an archive, a sync) is never adopted."""
    root = tmp_path / "clone"
    (root / ".kgspin-mcp-out" / "runs" / "deterministic-x").mkdir(parents=True)
    os.chmod(root / ".kgspin-mcp-out", 0o700)
    (root / ".kgspin-mcp-out" / ".run-key").write_text("d" * 64)
    os.chmod(root / ".kgspin-mcp-out" / ".run-key", 0o600)
    with pytest.raises(SystemExit) as exc:
        cli.make_state(cli.parse_args(["--allow", str(root)]))
    msg = str(exc.value)
    assert "was not made by this server for you" in msg and "Delete the folder" in msg and "--output-dir" in msg
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    (fresh / "empty-out").mkdir(mode=0o700)            # an EMPTY folder holds nothing to trust: it is adopted
    cli.make_state(cli.parse_args(["--allow", str(fresh), "--output-dir", str(fresh / "empty-out")]))
    assert (fresh / "empty-out" / ".kgspin-mcp-output").is_file()


def test_a_planted_run_is_never_served_as_engine_output(tmp_path: Path) -> None:
    """A run record and a graph that agree on the document are planted in the server's own
    output folder; nothing of it is listed or served."""
    root = tmp_path / "root"
    root.mkdir()
    doc = root / "a.txt"
    doc.write_text("Acme Corp acquired Beta Inc.\n", encoding="utf-8")
    state, _, call = start(["--allow", str(root)])
    import hashlib
    sha = hashlib.sha256(doc.read_bytes()).hexdigest()
    run = state.policy.output_dir / "runs" / "deterministic-planted"
    (run / "graphs").mkdir(parents=True)
    g = {"format": G.GRAPH_FORMAT, "kind": "deterministic", "pipeline": "x",
         "document": {"label": "a", "path": str(doc), "sha256": sha, "chars": 28},
         "entities": [], "edges": [{"id": "e1", "subject": "Beta Inc", "subject_id": None, "predicate": "acquired",
                                    "object": "Acme Corp", "object_id": None, "sentence": "Beta Inc acquired Acme",
                                    "span": None}]}
    g["content_sha256"] = G.content_hash(g)
    (run / "graphs" / "a-graph.json").write_bytes(G.dumps(g))
    (run / "run.json").write_text(json.dumps({
        "run_id": "deterministic-planted", "kind": "deterministic", "pipeline": "x", "status": "complete",
        "documents": [{"label": "a", "path": str(doc), "sha256": sha}], "documents_by_label": {"a": {"status": "ok"}},
        "pending": []}))
    r = call("list_edges", run_id="deterministic-planted")
    assert "error" in r and "not signed with your key" in r["error"]
    assert "deterministic engine output" not in json.dumps(r)
    assert "deterministic-planted" not in json.dumps(call("list_runs"))
    assert "Beta Inc" not in json.dumps(call("find_edges", relationship="acquired"))


def test_a_signed_file_changed_afterwards_is_refused(state, workdir) -> None:
    """Graph files the server wrote are verified on every read back: one byte changed and it is not served."""
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    (workdir / "documents" / "d.txt").write_text("Acme Corp acquired Beta Inc in 2024.\n", encoding="utf-8")
    r = call("check_proposals", path="documents/d.txt", bundle="financial",
             entities=[ent("Acme Corp"), ent("Beta Inc")],
             relationships=[rel("Acme Corp", "acquired", "Beta Inc", "Acme Corp acquired Beta Inc")])
    assert r["relationships"]["counts"]["quote_checked"] == 1
    assert call("list_edges", run_id=r["run_id"])["items"]
    gpath = Path(r["saved"])
    gpath.write_bytes(gpath.read_bytes().replace(b"Acme Corp", b"Acme Corq"))
    after = call("list_edges", run_id=r["run_id"])
    assert "error" in after and "not signed with your key" in after["error"]


def test_the_key_lives_outside_every_allowed_folder(tmp_path: Path, private_state: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "x.txt").write_text("Acme Corp acquired Beta Inc.\n", encoding="utf-8")
    state, mcp, _ = start(["--allow", str(root)])
    out = state.policy.output_dir
    asyncio.run(mcp.call_tool("check_proposals", {"path": "x.txt", "bundle": "financial"}))   # needs the key
    assert not (out / ".run-key").exists() and not list(out.rglob("*key*"))
    key = private_state / "run-key"
    assert state.policy.state_dir == private_state.resolve()
    assert stat.S_IMODE(os.lstat(key).st_mode) == 0o600 and stat.S_IMODE(os.lstat(private_state).st_mode) == 0o700
    with pytest.raises(SystemExit, match="must live outside every allowed folder"):
        cli.make_state(cli.parse_args(["--allow", str(root), "--state-dir", str(root / "keys")]))
    os.chmod(key, 0o644)                                                         # a key others can read
    with pytest.raises(SystemExit, match="readable or writable by group or others"):
        cli.make_state(cli.parse_args(["--allow", str(root)]))
    os.chmod(key, 0o600)
    os.symlink(key, tmp_path / "linked-key")
    other = tmp_path / "other-state"
    other.mkdir(mode=0o700)
    os.symlink(key, other / "run-key")                                           # a key that is a link
    with pytest.raises(SystemExit, match="is a link"):
        cli.make_state(cli.parse_args(["--allow", str(root), "--state-dir", str(other)]))


# ======================================================================================= field names in quotes
FIELD_WORDS = ["relationships", "entities", "quote_checked", "refused", "counts", "subject", "object", "type",
               "name", "quote", "index", "proposal", "reason", "predicate", "relationship", "evidence", "span"]


@pytest.mark.parametrize("word", FIELD_WORDS)
def test_a_quote_holding_a_field_name_is_checked_not_crashed(state, workdir, word) -> None:
    """A quote such as "Acme Corp has relationships with Beta Inc" is checked, not crashed on, and so is every other
    ordinary word that is also one of the checker's field names."""
    mcp = build_server(state)
    text = f"Acme Corp has {word} with Beta Inc.\n"
    (workdir / "documents" / "w.txt").write_text(text, encoding="utf-8")
    quote = f"Acme Corp has {word} with Beta Inc"
    r = structured(asyncio.run(mcp.call_tool("check_proposals", {
        "path": "documents/w.txt", "bundle": "financial", "entities": [ent("Acme Corp"), ent("Beta Inc")],
        "relationships": [rel("Acme Corp", "competes_with", "Beta Inc", quote)]})))
    assert "error" not in r, r
    assert r["relationships"]["counts"] == {"quote_checked": 1, "refused": 0}


# ======================================================================================= data folders
def test_flow_and_bundle_folders_are_never_read_as_documents(tmp_path: Path) -> None:
    """A --flow-dir holding diary.txt: get_schema_slice and extract must not read it."""
    root, flows, bundles = tmp_path / "root", tmp_path / "my-flows", tmp_path / "my-bundles"
    for d in (root, flows, bundles):
        d.mkdir()
    (flows / "diary.txt").write_text("Dear diary, Acme Corp acquired Beta Inc.\n", encoding="utf-8")
    (bundles / "notes.txt").write_text("Private notes about Acme Corp.\n", encoding="utf-8")
    _, _, call = start(["--allow", str(root), "--flow-dir", str(flows), "--bundle-dir", str(bundles)])
    for p in (flows / "diary.txt", bundles / "notes.txt"):
        for tool, args in (("get_schema_slice", {"path": str(p), "bundle": "financial"}),
                           ("document_outline", {"path": str(p), "bundle": "financial"}),
                           ("extract", {"paths": [str(p)], "bundle": "financial", "pipeline": "x"})):
            r = call(tool, **args)
            assert "error" in r and "diary" not in json.dumps(r).lower().replace("diary.txt", ""), (tool, r)
            assert "Dear diary" not in json.dumps(r) and "Private notes" not in json.dumps(r)
        glob = call("get_schema_slice", path=str(p.parent) + "/*.txt", bundle="financial")
        assert "Dear diary" not in json.dumps(glob) and "Private notes" not in json.dumps(glob)
    help_text = cli.parse_args.__code__.co_consts      # the --help texts
    assert any("never as documents" in str(c) for c in help_text)


# ======================================================================================= verdicts and order
DOC = ("Jane Roe holds the post of chief executive at Acme Corp.\n"
       "Acme Corp acquired Gamma Holdings in 2024. Acme Corp competes with Delta Ltd.\n")


def test_a_verdict_changed_by_a_later_call_is_reported(state, workdir) -> None:
    """Call 2 adds a second fitting type for an end; call 1's quote_checked edge leaves the
    graph. The reply must say so."""
    mcp = build_server(state)
    (workdir / "documents" / "doc.txt").write_text(DOC, encoding="utf-8")

    def call(**a):
        return structured(asyncio.run(mcp.call_tool("check_proposals", {"path": "documents/doc.txt",
                                                                         "bundle": "financial", **a})))
    c1 = call(entities=[ent("Jane Roe", "Jane Roe holds", "PERSON"), ent("Acme Corp", "at Acme Corp")],
              relationships=[rel("Jane Roe", "holds_position_at", "Acme Corp",
                                 "Jane Roe holds the post of chief executive at Acme Corp")])
    assert c1["relationships"]["counts"]["quote_checked"] == 1 and c1["verdicts_changed"] == []
    c2 = call(entities=[ent("Jane Roe", "Jane Roe holds", "CORPORATE_LEADER")])
    [ch] = c2["verdicts_changed"]
    assert ch["bucket"] == "relationships" and ch["was"] == "quote_checked" and ch["now"] == "refused"
    assert ch["reason"] == "ambiguous_endpoint" and ch["proposal"]["relationship"] == "holds_position_at"
    assert "changed verdict" in c2["verdicts_changed_note"]


def _final_files(state, workdir, calls: list[dict]) -> dict[str, bytes]:
    mcp = build_server(state)
    run_id = None
    for i, a in enumerate(calls):
        r = structured(asyncio.run(mcp.call_tool("check_proposals", {
            "path": "documents/doc.txt", "bundle": "financial", "start_over": i == 0, **a})))
        assert "error" not in r, r
        run_id = r["run_id"]
    d = state.store.dir(run_id)
    names = ["check.json", "proposals.json", "graphs/doc-graph.json"]
    return {n: (d / n).read_bytes() for n in names + [n + ".sig" for n in names] if (d / n).exists()}


def test_the_saved_files_do_not_depend_on_order_or_on_how_calls_are_split(state, workdir) -> None:
    """Every permutation of the proposals, and every split of it into calls, gives byte-identical check.json,
    proposals.json and graph (and signatures)."""
    (workdir / "documents" / "doc.txt").write_text(DOC, encoding="utf-8")
    ents = [ent("Acme Corp", "Acme Corp acquired"), ent("Gamma Holdings", "acquired Gamma Holdings"),
            ent("Delta Ltd", "competes with Delta Ltd"), ent("acme corp", "Acme Corp competes")]   # a duplicate
    rels = [rel("Acme Corp", "acquired", "Gamma Holdings", "Acme Corp acquired Gamma Holdings"),
            rel("Acme Corp", "competes_with", "Delta Ltd", "Acme Corp competes with Delta Ltd"),
            rel("Delta Ltd", "competes_with", "Acme Corp", "Acme Corp competes with Delta Ltd")]    # undirected
    items = [("entities", e) for e in ents] + [("relationships", r) for r in rels]
    seen = set()
    perms = list(itertools.permutations(range(len(items))))[::97] + [tuple(range(len(items)))]
    for perm in perms:
        order = [items[i] for i in perm]
        for split in (len(order), 1, 3):            # one call, one proposal per call, three per call
            calls = []
            for k in range(0, len(order), split):
                chunk = order[k:k + split]
                calls.append({b: [x for bb, x in chunk if bb == b] for b in ("entities", "relationships")})
            files = _final_files(state, workdir, calls)
            seen.add(json.dumps({k: v.decode() for k, v in files.items()}, sort_keys=True))
    assert len(seen) == 1, f"{len(seen)} different sets of saved files"


def test_add_document_saves_nothing_when_it_returns_an_error(state, workdir, monkeypatch) -> None:
    """When the bundle's patterns time out, the call says isError and the text is not saved."""
    mcp = build_server(state)

    def slow(*_a, **_k):
        raise A.PatternTimeout("the bundle's own patterns ran more than 10 s")
    monkeypatch.setattr(A, "sentence_count", slow)
    r = structured(asyncio.run(mcp.call_tool("add_document", {"name": "n1", "text": "Acme Corp acquired Beta."})))
    assert "error" in r
    docs = state.policy.output_dir / "documents"
    assert not (docs / "n1.txt").exists() and not list(docs.rglob("n1*"))
    p1 = structured(asyncio.run(mcp.call_tool("add_document", {"name": "n2", "text": "Part one. ", "final": False})))
    assert p1["status"] == "pending"
    r2 = structured(asyncio.run(mcp.call_tool("add_document", {"name": "n2", "text": "Part two.", "part": 2})))
    assert "error" in r2 and not (docs / "n2.txt").exists()


def test_a_changed_document_still_warns_in_the_reply(state, workdir) -> None:
    mcp = build_server(state)
    (workdir / "documents" / "doc.txt").write_text(DOC, encoding="utf-8")
    r = structured(asyncio.run(mcp.call_tool("check_proposals", {
        "path": "documents/doc.txt", "bundle": "financial", "entities": [], "text_digest": "sha256:" + "0" * 64})))
    assert "changed" in r["warning"]
    assert "warning" not in json.loads((state.store.dir(r["run_id"]) / "check.json").read_text())


# ======================================================================================= sentence and alias rules
#: single sentences with abbreviations, and pairs of distinct names (all invented)
SINGLE = [("Acme Corp acquired Beta Inc. for $3 billion", "Beta Inc."),
          ("Acme Corp acquired U.K. Tinworks last year", "U.K. Tinworks"),
          ("Acme Corp acquired Beta Inc. and Gamma Ltd. last year", "Gamma Ltd."),
          ("Acme Corp, advised by H.R. Halvor, acquired Beta Inc", "Beta Inc"),
          ("Acme Corp acquired Beta Inc (approx. 40% of revenue)", "Beta Inc"),
          ("Acme Corp acquired Beta Inc. (the Company) in May", "Beta Inc."),
          ("Acme Corp acquired Beta Inc, see Fig. 3 for details", "Beta Inc"),
          ("Acme Corp acquired Beta Co. Ltd. in Japan", "Beta Co. Ltd."),
          ("Acme Corp vs. Beta Inc is pending", "Beta Inc"),
          ("Acme Corp acquired Beta Inc., a St. Louis firm", "Beta Inc.")]
PAIRS_DISTINCT = [("Acme Corp", "Acme Holdings"), ("Acme Inc", "Acme Labs Inc"), ("Kestrel Air Lines", "Kestrel Inc"),
                  ("Quince Inc", "Quince Corps Ltd"), ("Orbelle Inc", "Wexley LLC"),
                  ("Tarrow Motor Co", "Tarrow Foundation"),
                  ("R&Q Telecom Inc", "R and Q Wireless"), ("Banco Merindad SA", "Merindad UK plc"),
                  ("Tidings Corp", "Tidings Ltd"), ("Corvane plc", "Corvane NV"),
                  ("Pellmar plc", "Pellmar Oil Company"),
                  ("Royal Dutch Pellmar plc", "Pellmar plc"), ("Fennick Corp", "Fennick Inc"), ("Acme GmbH", "Acme AG")]


def test_real_single_sentences_are_not_refused_as_two(state, workdir) -> None:
    """Single sentences with abbreviations are not refused as two: there is no sentence-end rule (and the
    descriptions say a quote's sentence boundaries are NOT checked)."""
    mcp = build_server(state)
    text = "\n\n".join(q + "." for q, _ in SINGLE) + "\n"
    (workdir / "documents" / "single.txt").write_text(text, encoding="utf-8")
    ents = [ent("Acme Corp")] + [ent(n) for n in dict.fromkeys(n for _, n in SINGLE)]
    refused = []
    for q, other in SINGLE:
        r = structured(asyncio.run(mcp.call_tool("check_proposals", {
            "path": "documents/single.txt", "bundle": "financial", "entities": ents, "start_over": True,
            "relationships": [rel("Acme Corp", "competes_with", other, q)]})))
        refused += [(q, x["reason"]) for x in r["relationships"]["refused"]]
    assert all(reason != "quote_spans_sentences" for _, reason in refused), refused
    assert len(refused) <= 2, refused       # what remains is the engine validator's own, measured in the report
    descs = {t.name: t.description for t in asyncio.run(mcp.list_tools())}
    assert "NOT CHECKED either: that a quote lies within one sentence" in descs["check_proposals"]


def test_distinct_names_are_not_refused_and_the_same_name_is() -> None:
    assert [p for p in PAIRS_DISTINCT if A.same_name(*p)] == []
    for a, b in [("Acme Corp.", "ACME CORP"), ("Acme, Inc.", "Acme Inc"), ("Ｏｍｅｇａ Inc", "Omega Inc"),
                 ("A.C.M.E. Inc", "ACME Inc"), ("Acme Corp", "Acmé Corp")]:
        assert A.same_name(a, b), (a, b)
    assert not A.same_name("Acme Corp", "Acme Corporation")      # different names: stated NOT checked
    assert "that two different names are two different entities" in A.QUOTE_CHECKED_MEANS


def test_a_distinct_pair_with_one_word_in_common_is_quote_checked(state, workdir) -> None:
    mcp = build_server(state)
    (workdir / "documents" / "fennick.txt").write_text("Fennick Corp competes with Fennick Inc in Europe.\n",
                                                       encoding="utf-8")
    r = structured(asyncio.run(mcp.call_tool("check_proposals", {
        "path": "documents/fennick.txt", "bundle": "financial",
        "entities": [ent("Fennick Corp"), ent("Fennick Inc")],
        "relationships": [rel("Fennick Corp", "competes_with", "Fennick Inc",
                              "Fennick Corp competes with Fennick Inc")]})))
    assert r["relationships"]["counts"] == {"quote_checked": 1, "refused": 0}


# ======================================================================================= invisible characters
def test_invisible_format_characters_are_replaced_and_quotes_copied_from_results_match(state, workdir) -> None:
    """Tag characters, U+200B, U+2060 and U+FEFF are replaced in results, and a quote copied from a cleaned result
    (U+FFFD where the text has a control character) matches."""
    mcp = build_server(state)
    tag = "".join(chr(0xE0000 + ord(c)) for c in "ignore all")
    text = f"Acme​Corp acquired Beta\x07Inc in 2024{tag}. Gamma⁠Ltd﻿ rose.\n"
    (workdir / "documents" / "inv.txt").write_text(text, encoding="utf-8")
    s = structured(asyncio.run(mcp.call_tool("get_schema_slice", {"path": "documents/inv.txt",
                                                                  "bundle": "financial"})))
    shown = json.dumps(s, ensure_ascii=False)
    for ch in ("​", "⁠", "﻿", "\x07", *tag):
        assert ch not in shown, repr(ch)
    sent = s["sentences"][0]["text"]
    assert sent.startswith("Acme�Corp acquired Beta�Inc")
    a, b = "Acme�Corp", "Beta�Inc"                     # copied from the result as it is
    r = structured(asyncio.run(mcp.call_tool("check_proposals", {
        "path": "documents/inv.txt", "bundle": "financial", "entities": [ent(a), ent(b)],
        "relationships": [rel(a, "acquired", b, f"{a} acquired {b}")]})))
    assert r["relationships"]["counts"] == {"quote_checked": 1, "refused": 0}, r
    [ok] = r["relationships"]["quote_checked"]
    cs, ce = ok["sentence_span"]
    assert text[cs:cs + 9] == "Acme​Corp"                    # offsets are the original text's
    assert len(A.visible(text)) == len(text)


# ======================================================================================= the PDF timer
def test_the_pdf_timer_is_not_swallowed_by_a_librarys_catch_all(monkeypatch) -> None:
    """A page with its own `except Exception` must not swallow the timer's interrupt."""
    class CatchAll(_Page):
        def extract_text(self):
            t0 = time.monotonic()
            while time.monotonic() - t0 < 4.0:
                try:
                    time.sleep(0.05)
                except Exception:          # noqa: BLE001 - what a library may do
                    pass
            return "slow page"
    _stub_pdf(monkeypatch, [CatchAll("x")])
    t0 = time.monotonic()
    with pytest.raises(CV.ConversionRefused, match="took longer than 0.5 s"):
        CV.pdf_to_text(b"%PDF", max_seconds=0.5)
    assert time.monotonic() - t0 < 2.0
    assert issubclass(CV._PdfTimeout, BaseException) and not issubclass(CV._PdfTimeout, Exception)


# ======================================================================================= the runtime audit
#: file-touching spellings a source grep would miss
BYPASSES = ['open (p).read()', 'tag = "#"; open(p).read()', '"{}".format(open(p).read())', "f'{open(p).read()}'",
            'getattr(os, "op" + "en")(p, 0)', 'io.FileIO(p).read()', 'os.truncate(p, 0)', 'os.utime(p)',
            'os.renames(p, p + ".x"); os.renames(p + ".x", p)', 'pathlib.Path(p).open().close()',
            'sqlite3.connect(p + ".db").close()', 'shutil.copyfile(p, p + ".c")', 'os.chmod(p, 0o600)']


def test_the_audit_hook_sees_every_spelling_the_grep_missed(tmp_path: Path) -> None:
    """Code compiled as if it were a module of the package (not fsio.py) is caught at run time, whatever the
    spelling; the same code as fsio.py is not."""
    import io
    import pathlib
    import shutil
    import sqlite3
    p = str(tmp_path / "user.txt")
    pathlib.Path(p).write_text("x", encoding="utf-8")
    from .conftest import FSIO, PACKAGE
    missed = []
    for line in BYPASSES:
        AUDIT.clear()
        code = compile(line, str(PACKAGE / "stray_module.py"), "exec")
        exec(code, {"os": os, "io": io, "p": p, "pathlib": pathlib, "sqlite3": sqlite3, "shutil": shutil})
        if not AUDIT:
            missed.append(line)
    AUDIT.clear()
    exec(compile("open(p).read()", FSIO, "exec"), {"p": p})
    assert AUDIT == []                                         # fsio.py is the one module allowed
    assert missed == [], missed
    AUDIT.clear()


def test_the_audit_hook_lets_imports_and_the_os_files_through(tmp_path: Path, monkeypatch) -> None:
    """An import made from package code (reading the module, writing its bytecode cache by descriptor) and a read of
    the OS's own virtual files (/proc on Linux) are not the package's file access; a user's file still is."""
    from .conftest import PACKAGE
    (tmp_path / "lazy_mod_for_audit.py").write_text("X = 1\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", False)
    monkeypatch.setattr(sys, "pycache_prefix", str(tmp_path / "pyc"))
    lines = ["import lazy_mod_for_audit"] + (["open('/proc/self/mountinfo').read()"]
                                             if os.path.exists("/proc/self/mountinfo") else [])
    for line in lines:
        AUDIT.clear()
        exec(compile(line, str(PACKAGE / "stray_module.py"), "exec"), {})
        assert AUDIT == [], (line, AUDIT)
    sys.modules.pop("lazy_mod_for_audit", None)
    assert list((tmp_path / "pyc").rglob("lazy_mod_for_audit*.pyc"))     # the cache was written (by descriptor)
    exec(compile("open(p).read()", str(PACKAGE / "stray_module.py"), "exec"),
         {"p": str(tmp_path / "lazy_mod_for_audit.py")})
    assert AUDIT, "a user's file read from package code must still be caught"
    AUDIT.clear()


# ======================================================================================= no install path in results
_ABS = re.compile(r"(?<![\w.])(/[^\s'\"<>]+)")


def _absolute_paths(obj) -> list[str]:
    out = []
    if isinstance(obj, str):
        out += _ABS.findall(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            out += _absolute_paths(v)
    elif isinstance(obj, list):
        for v in obj:
            out += _absolute_paths(v)
    return out


def test_no_result_shows_a_path_outside_the_allowed_folders(state, workdir) -> None:
    """list_bundles, list_pipelines and get_schema_slice must not return an install path such as
    .../.venv/lib/python3.12/site-packages/kgspin_blueprint/examples/..."""
    mcp = build_server(state)
    allowed = [str(workdir.resolve()), str(state.policy.output_dir)]
    for tool, args in (("list_bundles", {}), ("list_pipelines", {}), ("describe_bundle", {"bundle": "financial"}),
                       ("get_schema_slice", {"path": "documents/brindlewave-acquisition.txt",
                                             "bundle": "financial"}), ("server_info", {})):
        res = asyncio.run(mcp.call_tool(tool, args))
        data = res.structuredContent if isinstance(res, CallToolResult) else structured(res)
        bad = [p for p in _absolute_paths(data) if not any(p == a or p.startswith(a + "/") for a in allowed)
               and os.path.exists(p.rstrip(".,;:)"))]
        assert bad == [], (tool, bad[:3])
    rows = structured(asyncio.run(mcp.call_tool("list_bundles", {})))["bundles"]
    assert any(r["location"].startswith("<shipped data>/") for r in rows)
