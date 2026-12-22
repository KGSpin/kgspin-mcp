"""Safety and correctness rules, one test per behaviour."""

from __future__ import annotations

import asyncio
import json
import os
import tomllib
import xml.dom.minidom
from pathlib import Path

import pytest

from kgspin_mcp import export as X
from kgspin_mcp import graph as G
from kgspin_mcp import runs as R
from kgspin_mcp import shell as UI
from kgspin_mcp import view as V
from kgspin_mcp.documents import DocumentsRefused, Limits, collect
from kgspin_mcp.paths import PathPolicy, PathRefused, excluded_folder
from kgspin_mcp.server import build_server

from .conftest import structured, view_of
from .test_questions import ACQ, PART, acq_output, make_run, part_output

ROOT = Path(__file__).resolve().parents[1]


# --------------------------------------------------------------------------------------- excluded folders
@pytest.fixture
def tree(tmp_path: Path) -> PathPolicy:
    for folder in ("docs", "holdout", ".secret", "Goldfinch-filings", "marigold", "gold_v2"):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "a.txt").write_text("Acme acquired Beta.", encoding="utf-8")
    return PathPolicy([tmp_path], tmp_path / "out")


def test_markers_are_whole_words() -> None:
    assert excluded_folder("Goldfinch-filings") is None and excluded_folder("marigold") is None
    assert excluded_folder("gold_v2") and excluded_folder("my-Holdout") and excluded_folder("sealed set")
    assert excluded_folder(".secret") == "a hidden folder" and excluded_folder("node_modules")


def test_every_entry_point_applies_the_rule(tree: PathPolicy) -> None:
    root = tree.base
    with pytest.raises(PathRefused, match="treated as answer data, never read as source documents"):
        collect([str(root / "holdout" / "a.txt")], tree, Limits())              # explicit path: refused
    docs, notes = collect(["**/*.txt"], tree, Limits())                          # glob: skipped, with a note
    assert sorted(str(d.path.relative_to(root)) for d in docs) == ["Goldfinch-filings/a.txt", "docs/a.txt",
                                                                    "marigold/a.txt"]
    assert any("holdout" in n for n in notes) and any("gold_v2" in n for n in notes)
    with pytest.raises(PathRefused, match="hidden folder"):
        collect([".secret/*.txt"], tree, Limits())
    walked, _ = collect(["."], tree, Limits(), recursive=True)
    assert {d.path.parent.name for d in walked} == {"docs", "Goldfinch-filings", "marigold"}
    # an operator who allows such a folder itself may read it: the rule applies below the root
    inner = PathPolicy([root / ".secret"], root / ".secret" / "out")
    assert [d.path.name for d in collect([str(root / ".secret" / "a.txt")], inner, Limits())[0]] == ["a.txt"]


def test_tools_refuse_such_paths(state, workdir) -> None:
    (workdir / "holdout").mkdir()
    (workdir / "holdout" / "a.txt").write_text(ACQ, encoding="utf-8")
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    r = call("check_proposals", path="holdout/a.txt", bundle="financial", relationships=[])
    assert "treated as answer data" in r["error"]
    assert "treated as answer data" in call("get_schema_slice", path="holdout/a.txt", bundle="financial")["error"]



# --------------------------------------------------------------------------------------- engine identity
def test_run_identity_includes_the_engine(workdir) -> None:
    from kgspin_mcp.documents import Document
    flow = workdir / "flow.yaml"
    flow.write_text("name: x\n", encoding="utf-8")
    doc = Document(workdir / "a.txt", "a", 1, "0" * 64)
    req = R.RunRequest(documents=[doc], bundle=flow, bundle_sha256="b", pipeline="p", flow_path=flow, flow_dirs=[],
                       flow_sha256="f", genre=None, kind="deterministic",
                       engine={"kgspin-core": "0.3.3", "models": []})
    other = R.RunRequest(**{**req.__dict__, "engine": {"kgspin-core": "0.3.4", "models": []}})
    assert req.key(b"k" * 32) != other.key(b"k" * 32)


def test_extract_records_the_engine_and_the_page_shows_it(state, fake_runner, monkeypatch) -> None:
    from kgspin_mcp import catalog as C

    from .test_server import ready
    monkeypatch.setattr(C, "pipeline_status", lambda *a: {**ready(*a), "models": [
        {"kind": "ner", "name": "some/model", "revision": "abc123", "downloaded": True}]})
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    d = call("check_determinism", paths=["documents"], bundle="financial")
    m = state.store.manifest(d["run_1"]["run_id"])
    assert m["engine"]["kgspin-core"] == R.installed_versions()["kgspin-core"]
    assert m["engine"]["models"] == [{"kind": "ner", "name": "some/model", "revision": "abc123"}]
    assert m["engine"]["document_type_sha256"] and d["engine"] == m["engine"]
    assert d["request"] == R.base_run_id(d["run_1"]["run_id"])
    v = view_of(call("render_view", run_id=d["run_2"]["run_id"]))
    assert v["runs"][0]["engine"] == m["engine"] and "engine (recorded in the run)" in UI.JS


# --------------------------------------------------------------------------------------- degraded output
def test_degraded_documents_run_again_and_are_marked(state, fake_runner, monkeypatch) -> None:
    from kgspin_mcp import catalog as C

    from .test_server import ready
    monkeypatch.setattr(C, "pipeline_status", ready)
    monkeypatch.setattr(R, "ENV_ALLOWLIST", R.ENV_ALLOWLIST + ("KGSPIN_FAKE_RC",))   # the stand-in's switch
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    monkeypatch.setenv("KGSPIN_FAKE_RC", "3")
    r = call("extract", paths=["documents"], bundle="financial", pipeline="discovery_deep", wait_seconds=60)
    m = state.store.manifest(r["run_id"])
    assert {v["status"] for v in m["documents_by_label"].values()} == {"degraded"}
    v = call("render_view", run_id=r["run_id"])
    assert v["degraded_documents"] and "degraded document" in v["_text"]
    vd = view_of(v)
    assert all(d.get("degraded") for d in vd["documents"]) and all(e.get("degraded") for e in vd["edges"])
    assert "degraded documents" in dict(view_of(v)["summary"])
    monkeypatch.setenv("KGSPIN_FAKE_RC", "0")
    again = call("extract", paths=["documents"], bundle="financial", pipeline="discovery_deep", wait_seconds=60)
    assert again["run_id"] == r["run_id"] and again["how"] == "resumed"         # not "reused": it ran again
    m = state.store.manifest(r["run_id"])
    assert {v["status"] for v in m["documents_by_label"].values()} == {"ok"}


# --------------------------------------------------------------------------------------- environment allowlist
def test_engine_env_is_an_allowlist() -> None:
    base = {"PATH": "/bin", "HOME": "/h", "LC_ALL": "C", "HF_HOME": "/c", "KGSPIN_X": "1", "AWS_SECRET": "s",
            "OPENAI_API_KEY": "k", "OPENROUTER_API_KEY": "k", "GEMINI_API_KEY": "k", "SOME_TOKEN": "t",
            "KGSPIN_DATA_ROOT": "/d", "KGSPIN_ADMIN_URL": "http://x", "LC_SECRET": "s"}
    env = R.engine_env(base, (), False)
    # explicit names only: no prefix passes (KGSPIN_ADMIN_URL, LC_SECRET and KGSPIN_X are not on the list)
    assert set(env) - set(R.RUN_ENV) - set(R.OFFLINE_ENV) == {"PATH", "HOME", "LC_ALL", "HF_HOME", "KGSPIN_DATA_ROOT"}
    assert not any(a.endswith("*") for a in R.ENV_ALLOWLIST)
    child = R.child_env(base)
    assert set(child) - set(R.OFFLINE_ENV) == {"PATH", "HOME", "LC_ALL"}
    env = R.engine_env(base, ("OPENROUTER_API_KEY",), False)
    assert "OPENROUTER_API_KEY" in env and "GEMINI_API_KEY" not in env and "OPENAI_API_KEY" not in env


def test_provider_variables_are_one_providers() -> None:
    from kgspin_mcp.catalog import provider_variables
    assert provider_variables("gemini", {}) == ("GEMINI_API_KEY", "GOOGLE_GENAI_API_KEY")
    assert provider_variables("", {"ANTHROPIC_API_KEY": "k"}) == ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
    assert provider_variables("", {}) == ()


def test_the_engine_process_gets_only_the_allowlist(state, fake_runner, monkeypatch) -> None:
    from kgspin_mcp import catalog as C

    from .test_server import ready
    monkeypatch.setattr(C, "pipeline_status", ready)
    monkeypatch.setenv("UNRELATED_SECRET_FOR_TEST", "x")
    mcp = build_server(state)
    r = structured(asyncio.run(mcp.call_tool("extract", {"paths": ["documents"], "bundle": "financial",
                                                         "pipeline": "discovery_deep", "wait_seconds": 60})))
    names = json.loads((state.store.dir(r["run_id"]) / "engine" / "env-names.json").read_text())
    assert "UNRELATED_SECRET_FOR_TEST" not in names and "PATH" in names
    os_added = ("PWD", "SHLVL", "_", "__CF_USER_TEXT_ENCODING")      # set by the OS or interpreter, not passed
    assert all(R._allowed(n) or n in R.RUN_ENV or n in R.OFFLINE_ENV or n in os_added for n in names)
    assert sorted(state.store.manifest(r["run_id"])["cost_and_network"]["environment_names"]) == \
        sorted(n for n in names if n not in os_added)


# --------------------------------------------------------------------------------------- assistant-proposed facts
def test_no_llm_calls_claim_for_assistant_results() -> None:
    d = {"counts": {"edges_by_kind": {"assistant-proposed": 3}, "edges": 3, "entities": 2, "nodes": 2},
         "documents": [{"path": "/a.txt"}], "scope": {},
         "runs": [{"kind": "assistant-proposed", "cost_and_network": R.IN_PROCESS_FACTS, "determinism": None}]}
    assert dict(V.summary(d))["LLM calls"] == V.ASSISTANT_CALLS
    assert "llm_calls" not in R.IN_PROCESS_FACTS and R.IN_PROCESS_FACTS["engine_process"] is False


# --------------------------------------------------------------------------------------- exports
def test_exports_are_safe() -> None:
    e = {"run_id": "r", "edge_id": "e", "kind": "engine", "subject": "=HYPERLINK(\"x\")", "subject_type": "T",
         "relationship": "r", "object": "-1+2", "object_type": "T", "source_file": "/a.txt", "char_start": 0,
         "char_end": 1, "sentence": "@SUM(1)\x0b\x0c", "trace": {}, "source": "n1", "target": "n1"}
    rows = X.csv_text([e]).splitlines()[1]
    assert "'=HYPERLINK" in rows and "'-1+2" in rows and "'@SUM" in rows
    node = {"id": "n1", "name": "a\x0cb", "type": "T", "grouped_by": "name", "members_total": 1, "files": []}
    xml.dom.minidom.parseString(X.graphml_text([node], [e]))           # parses: no characters outside XML 1.0


# --------------------------------------------------------------------------------------- key only when stated
def test_the_last_key_is_used_only_for_the_same_runs(state, workdir) -> None:
    make_run(state, workdir, "run-a", {"acq": (ACQ, acq_output())})
    make_run(state, workdir, "run-b", {"part": (PART, part_output())})
    (workdir / "keys").mkdir()
    key = workdir / "keys" / "k.json"
    key.write_text(json.dumps([{"subject": "Brindlewave Systems", "relationship": "acquired",
                                "object": "Quillmoor Analytics"}]), encoding="utf-8")
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    call("compare_to_key", key=str(key), run_id="run-a")
    other = call("render_view", run_id="run-b")
    assert other["answer_key"]["path"] is None and "key" not in view_of(other) and "No answer key" in other["_text"]
    same = call("render_view", run_id="run-a")
    assert same["answer_key"]["path"] == str(key) and len(same["answer_key"]["sha256"]) == 64
    assert "key" not in structured(asyncio.run(mcp.call_tool("export_graph", {"run_id": "run-a"})))


# --------------------------------------------------------------------------------------- reused pids
def test_a_pid_with_another_start_time_is_not_the_run(state, workdir, monkeypatch) -> None:
    make_run(state, workdir, "run-x", {"acq": (ACQ, acq_output())}, status="running", pid=os.getpid())
    m = state.store.manifest("run-x")
    assert state.store._alive("run-x", m)
    m["pid_started"] = "Mon Jan  1 00:00:00 2001"
    state.policy.out.write_signed(state.store.dir("run-x") / "run.json", json.dumps(m).encode())
    killed = []
    monkeypatch.setattr(R.os, "killpg", lambda *a: killed.append(a))
    assert state.store.cancel("run-x")["status"] != "running" and killed == []
    assert not state.store._alive("run-x", {**m, "pid_started": None})       # no start time recorded: not ours


# --------------------------------------------------------------------------------------- run ids
@pytest.mark.parametrize("bad", [".", "..", ".hidden", "a..b", "a/b", ""])
def test_malformed_run_ids_are_refused(state, bad) -> None:
    with pytest.raises(ValueError):
        state.store.dir(bad)
    assert state.store.dir("a.b-c_1").name == "a.b-c_1"



# --------------------------------------------------------------------------------------- bridge ordering
def test_size_reports_start_after_initialized_and_init_errors_show() -> None:
    js = UI.JS
    init = js.index("method:'ui/notifications/initialized'")
    first_size = js.index("new ResizeObserver(size)")
    assert init < first_size and js.count("new ResizeObserver(size)") == 1
    assert "if(m.error){status('The host refused to start this view" in js


# --------------------------------------------------------------------------------------- edge ids
def test_edge_ids_unique_and_stable_without_spans() -> None:
    text = "Acme competes with Beta. Acme competes with Beta again."
    rel = {"subject": "x:acme", "predicate": "competes_with", "object": "x:beta"}
    out = {"admitted_entities": [], "relationships": [{**rel, "evidence": "Acme competes with Beta."},
                                                      {**rel, "evidence": "Acme competes with Beta again."},
                                                      {**rel, "evidence": "Acme competes with Beta again."}]}
    g1 = G.from_engine_output(out, "d", Path("/d.txt"), text, "deterministic")
    g2 = G.from_engine_output(out, "d", Path("/d.txt"), text, "deterministic")
    ids = [e["id"] for e in g1["edges"]]
    assert len(set(ids)) == 3 and ids == [e["id"] for e in g2["edges"]]


# --------------------------------------------------------------------------------------- bounded reads
def test_caps_and_one_read_per_document(state, workdir, monkeypatch) -> None:
    make_run(state, workdir, "run-a", {"acq": (ACQ, acq_output()), "part": (PART, part_output())})
    reads: list[str] = []
    real = state.policy.read
    monkeypatch.setattr(state.policy, "read", lambda p, *a, **k: (reads.append(str(p)) if str(p).endswith(".txt")
                                                                 else None) or real(p, *a, **k))
    (workdir / "keys").mkdir()
    key = workdir / "keys" / "k.json"
    key.write_text(json.dumps([{"subject": "Brindlewave Systems", "relationship": "acquired", "object": "x",
                                "status": "not_asserted", "reason": "r", "sentence": "s"}]), encoding="utf-8")
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    assert "error" not in call("render_view", key=str(key))
    assert len(reads) == len(set(reads)) == 2
    monkeypatch.setattr(V, "MAX_VIEW_EDGES", 3)
    err = call("render_view")["error"]
    assert "over the cap of 3" in err and "paths=" in err
    state.limits = Limits(max_files=1)
    err = call("find_edges", relationship="acquired")["error"]
    assert "more than 1 documents" in err and "run_id" in err


# --------------------------------------------------------------------------------------- packaging
def test_the_report_files_ship_in_the_wheel() -> None:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["hatch"]["build"]
    wheel = cfg["targets"]["wheel"]
    assert wheel["packages"] == ["src/kgspin_mcp"] and not wheel.get("exclude") and not cfg.get("exclude")
    for name in ("report.js", "report.css"):
        f = ROOT / "src" / "kgspin_mcp" / "report" / name
        assert f.is_file() and f.read_text(encoding="utf-8") in (UI.JS, UI.CSS)
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").split() if (ROOT / ".gitignore").is_file() else []
    assert not any(p in ignored for p in ("*.js", "*.css", "report/", "report"))   # hatch honours .gitignore


def test_build_the_wheel_if_a_builder_is_installed(tmp_path) -> None:
    pytest.importorskip("hatchling", reason="hatchling is not installed in this environment; nothing is installed")
    import zipfile

    from hatchling.builders.wheel import WheelBuilder
    path = WheelBuilder(str(ROOT)).build_standard(str(tmp_path))
    names = zipfile.ZipFile(path).namelist()
    assert "kgspin_mcp/report/report.js" in names and "kgspin_mcp/report/report.css" in names


# --------------------------------------------------------------------------------------- one path check
#: every tool parameter, sorted into the ones that name a file or folder (each must go through PathPolicy.source)
#: and the ones that do not. A new parameter must be added to one of the two, so no tool can skip the check.
PATH_PARAMS = {"path", "paths", "bundle", "key"}
NOT_PATH_PARAMS = {"answer", "cited_edge_ids", "compare_runs", "compile", "document", "document_type", "edge_id",
                   "end_sentence", "entities", "entity", "entity_a", "entity_b", "final", "force", "format",
                   "group_by_name", "include_html", "limit", "main_entity", "main_entity_aliases", "max_sentences",
                   "mermaid", "model", "name", "object", "object_type", "offset", "part", "pipeline", "provider",
                   "question", "recursive", "relationship", "relationships", "replace", "run_id", "source_url",
                   "start_over", "start_sentence", "subject", "subject_type", "text", "text_digest", "type", "type_a",
                   "type_b", "upstream", "wait_seconds"}
#: a valid value for each parameter a probe call needs besides the one probed
FILL = {"path": "documents/brindlewave-acquisition.txt", "paths": ["documents"], "bundle": "financial",
        "run_id": "r", "edge_id": "e", "entity": "x", "entity_a": "x", "entity_b": "y", "relationship": "acquired",
        "name": "n", "text": "t", "key": "key.json"}


def _tools(mcp) -> list:
    return asyncio.run(mcp.list_tools())


def test_every_tool_parameter_is_sorted_into_path_or_not(state) -> None:
    seen = {p for t in _tools(build_server(state)) for p in t.inputSchema.get("properties", {})}
    new = seen - PATH_PARAMS - NOT_PATH_PARAMS
    assert not new, f"classify the new parameter(s) as a path or not: {new}"


def test_every_tool_that_takes_a_path_goes_through_the_one_policy(state, workdir, monkeypatch) -> None:
    hidden = workdir / ".private"
    hidden.mkdir()
    (workdir / "key.json").write_text("[]", encoding="utf-8")
    for n in ("x.txt", "x.json", "x.yaml", "x.compiled.json"):
        (hidden / n).write_text("{}", encoding="utf-8")
    checked: list[str] = []
    real = PathPolicy.source

    def spy(self, path, as_given=None, **kw):
        checked.append(str(path))
        return real(self, path, as_given, **kw)
    monkeypatch.setattr(PathPolicy, "source", spy)
    mcp = build_server(state)
    probes = {"path": ".private/x.txt", "paths": [".private/x.txt"], "bundle": ".private/x.compiled.json",
              "key": ".private/x.json"}
    probed = []
    for t in _tools(mcp):
        props, required = t.inputSchema.get("properties", {}), set(t.inputSchema.get("required", []))
        for param in sorted(set(props) & PATH_PARAMS):
            args = {k: FILL[k] for k in required if k != param}
            args[param] = (".private/x.yaml" if t.name == "validate_bundle" else probes[param])
            checked.clear()
            r = structured(asyncio.run(mcp.call_tool(t.name, args)))
            assert "hidden folder" in r.get("error", ""), (t.name, param, r)
            assert any(".private" in c for c in checked), (t.name, param, checked)
            probed.append((t.name, param))
    assert len(probed) >= 12 and ("validate_bundle", "path") in probed and ("describe_bundle", "bundle") in probed


def test_a_bundle_path_must_be_a_yaml_source_or_a_compiled_bundle(state, workdir) -> None:
    (workdir / "notes.json").write_text('{"token": "x"}', encoding="utf-8")
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    assert "must end in .yaml or .compiled.json" in call("validate_bundle", path="notes.json")["error"]
    assert "must end in .compiled.json" in call("describe_bundle", bundle="notes.json")["error"]
    assert "token" not in json.dumps(call("validate_bundle", path="notes.json"))


# --------------------------------------------------------------------------------------- globs and refusals
@pytest.fixture
def fenced(tmp_path: Path) -> tuple[PathPolicy, Path, Path]:
    allowed, outside = tmp_path / "a" / "b", tmp_path / "secret"
    for d in (allowed, outside, tmp_path / "a" / "bc"):
        d.mkdir(parents=True)
    (outside / "id.txt").write_text("secret text", encoding="utf-8")
    (tmp_path / "a" / "bc" / "sib.txt").write_text("sibling text", encoding="utf-8")
    (allowed / "ok.txt").write_text("Acme acquired Beta.", encoding="utf-8")
    os.symlink(outside, allowed / "linkdir")
    os.symlink(outside / "id.txt", allowed / "link.txt")
    return PathPolicy([allowed], allowed / "out"), allowed, outside


def test_a_glob_outside_the_allowed_folders_is_refused_before_any_folder_is_read(fenced, monkeypatch) -> None:
    pol, allowed, outside = fenced
    listed: list[str] = []
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda d=".": (listed.append(os.path.realpath(d)), real(d))[1])
    for pattern in (str(outside) + "/*", "linkdir/*", "../*/*.txt", "../bc/*", "~/*"):
        with pytest.raises(PathRefused):
            collect([pattern], pol, Limits())
    docs, notes = collect(["*/*.txt", "**/*.txt", "*.txt"], pol, Limits())
    assert [d.path.name for d in docs] == ["ok.txt"]
    assert all(str(outside) not in p and not p.endswith("/bc") for p in listed), listed
    assert all(str(outside) not in n for n in notes), notes


def test_a_refusal_names_the_path_as_given_never_what_it_resolves_to(fenced) -> None:
    pol, allowed, outside = fenced
    for given in ("link.txt", "linkdir/id.txt", "linkdir/*", "~/never-there.txt", "../bc/sib.txt"):
        with pytest.raises(PathRefused) as exc:
            collect([given], pol, Limits())
        msg = str(exc.value)
        assert repr(given) in msg and str(outside) not in msg and str(allowed) not in msg
        assert os.path.expanduser("~") not in msg
    for given in ("x/" * 3000 + "a.txt", "ok\x00.txt"):                  # an unusable path: refused, as given
        with pytest.raises(PathRefused, match="not a usable path") as exc:
            collect([given], pol, Limits())
        assert str(allowed) not in str(exc.value)
    docs, notes = collect(["*.txt"], pol, Limits())                      # a link matched by a glob: a note, as given
    assert [d.path.name for d in docs] == ["ok.txt"] and any("'./link.txt'" in n for n in notes)
    assert all(str(outside) not in n for n in notes)


def test_a_different_spelling_of_an_allowed_root_is_decided_by_file_identity(tmp_path: Path) -> None:
    root = tmp_path / "docs"
    root.mkdir()
    (root / "a.txt").write_text("x", encoding="utf-8")
    (tmp_path / "docs2").mkdir()
    (tmp_path / "docs2" / "a.txt").write_text("y", encoding="utf-8")
    pol = PathPolicy([root], root / "out")
    if not (tmp_path / "DOCS").exists():
        pytest.skip("this volume is case-sensitive")
    assert pol.source(tmp_path / "DOCS" / "a.txt").read_text() == "x"
    with pytest.raises(PathRefused):
        pol.source(tmp_path / "DOCS2" / "a.txt")
    with pytest.raises(PathRefused):
        pol.source(tmp_path / "Docs" / ".." / "docs2" / "a.txt")


# --------------------------------------------------------------------------------------- size caps
def test_every_file_kind_is_capped_on_its_raw_bytes_before_it_is_read(tmp_path: Path, monkeypatch) -> None:
    pol = PathPolicy([tmp_path], tmp_path / "out")
    (tmp_path / "big.html").write_bytes(b"<div>" * 300 + b"x")                  # 1501 raw bytes, 1 byte of text
    (tmp_path / "big.pdf").write_bytes(b"%PDF" + b"0" * 2000)
    (tmp_path / "small.txt").write_text("Acme acquired Beta.", encoding="utf-8")
    read: list[str] = []
    monkeypatch.setattr("kgspin_mcp.convert.convert", lambda suffix, data, max_chars=0: read.append(suffix) or "text\n")
    docs, notes = collect(["big.html", "big.pdf", "small.txt"], pol, Limits(max_file_bytes=1000))
    assert [d.path.name for d in docs] == ["small.txt"] and read == []
    assert any("big.html" in n and "1501 bytes is over the per-file cap" in n for n in notes)
    assert any("big.pdf" in n and "2004 bytes is over the per-file cap" in n for n in notes)
    with pytest.raises(DocumentsRefused, match="add up to more than"):     # raw bytes count toward the total
        collect(["big.html", "small.txt"], pol, Limits(max_file_bytes=2000, max_total_bytes=1510))


def test_a_pdf_over_the_page_cap_is_refused_before_a_page_is_read(monkeypatch) -> None:
    """pypdf is an optional extra: this checks the cap with a stand-in for its reader."""
    import sys
    import types

    from kgspin_mcp import convert as CV
    extracted: list[int] = []

    class Page:
        def extract_text(self):
            extracted.append(1)
            return "page text"

    n = CV.MAX_PDF_PAGES + 1

    class Reader:
        def __init__(self, _stream):
            self.pages = [Page() for _ in range(n)]
    monkeypatch.setitem(sys.modules, "pypdf", types.SimpleNamespace(PdfReader=Reader))
    monkeypatch.setattr(CV, "pdf_library", lambda: ("pypdf", "stub"))
    with pytest.raises(CV.ConversionRefused, match="over the cap of"):
        CV.pdf_to_text(b"%PDF")
    assert extracted == []
    monkeypatch.setattr(CV, "MAX_PDF_PAGES", CV.MAX_PDF_PAGES + 1)
    assert CV.pdf_to_text(b"%PDF").startswith("page text")


# --------------------------------------------------------------------------------------- start-up
def test_the_server_refuses_to_start_without_an_allowed_folder() -> None:
    from kgspin_mcp import cli
    with pytest.raises(SystemExit) as exc:
        cli.make_state(cli.parse_args([]))
    assert str(exc.value) == cli.NO_ALLOW and "\n" not in cli.NO_ALLOW and "--allow" in cli.NO_ALLOW


# --------------------------------------------------------------------------------------- writes
def test_an_atomic_write_never_follows_a_planted_link(tmp_path: Path, monkeypatch) -> None:
    from kgspin_mcp import fsio
    victim = tmp_path / "victim.txt"
    victim.write_text("keep", encoding="utf-8")
    out = tmp_path / "out"
    out.mkdir(mode=0o700)
    w = fsio.OutputDir(out)
    w.ready()
    target = out / "docs" / "a.txt"
    target.parent.mkdir()
    os.symlink(victim, target.parent / "a.txt.tmp")                             # the old fixed temporary name
    w.write(target, b"new")
    assert target.read_bytes() == b"new" and victim.read_text() == "keep" and not target.is_symlink()
    monkeypatch.setattr(fsio.secrets, "token_hex", lambda n: "guessed")
    os.symlink(victim, target.parent / ".a.txt.guessed.tmp")                    # even a guessed random name
    with pytest.raises(FileExistsError):
        w.write(target, b"newer")
    assert victim.read_text() == "keep" and target.read_bytes() == b"new"


def test_replace_overwrites_only_a_file_this_server_wrote(state) -> None:
    from kgspin_mcp.documents import documents_dir
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    mine = documents_dir(state.policy) / "mine.txt"
    mine.write_text("A text the user put here.", encoding="utf-8")
    r = call("add_document", name="mine", text="Something else.", replace=True)
    assert "this server did not write it" in r["error"]
    assert "at most 120 characters" in call("add_document", name="x" * 5000, text="t")["error"]
    assert mine.read_text(encoding="utf-8") == "A text the user put here."
    assert call("add_document", name="ours", text="First text.")["status"] == "saved"
    assert call("add_document", name="ours", text="Second text.", replace=True)["status"] == "replaced"


# --------------------------------------------------------------------------------------- canonical order
def test_proposal_order_across_calls_does_not_change_the_graph(state, workdir) -> None:
    ents = [{"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems announced"},
            {"name": "Quillmoor Analytics", "type": "COMPANY", "quote": "acquired Quillmoor Analytics"},
            {"name": "Tarnfield Robotics", "type": "COMPANY", "quote": "competes with Tarnfield Robotics"}]
    rels = [{"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics",
             "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"},
            {"subject": "Brindlewave Systems", "relationship": "competes_with", "object": "Tarnfield Robotics",
             "quote": "Brindlewave Systems competes with Tarnfield Robotics"}]
    mcp = build_server(state)

    def call(tool, **a):
        return structured(asyncio.run(mcp.call_tool(tool, a)))
    doc = "documents/brindlewave-acquisition.txt"
    hashes = []
    for calls in ([(ents, rels)], [(ents[::-1][:1], rels[1:]), (ents[::-1][1:], rels[:1])]):
        for i, (e, r) in enumerate(calls):
            out = call("check_proposals", path=doc, bundle="financial", entities=e, relationships=r, start_over=i == 0)
        hashes.append(json.loads(Path(out["saved"]).read_text())["content_sha256"])
    assert hashes[0] == hashes[1] and out["document_total"]["relationships"]["quote_checked"] == 2
