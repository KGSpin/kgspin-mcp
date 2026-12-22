from __future__ import annotations

import json
import os
import stat
import sys
from pathlib import Path

import pytest
from mcp.types import CallToolResult

from kgspin_mcp.catalog import Catalog, shipped_roots
from kgspin_mcp.documents import Limits
from kgspin_mcp.paths import PathPolicy
from kgspin_mcp.runs import RunStore
from kgspin_mcp.server import ServerState

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "documents"

# ------------------------------------------------------------------------------------------ the file-access audit
#: the package's source folder: a file event whose nearest non-library caller is here (other than fsio.py) fails
PACKAGE = Path(__import__("kgspin_mcp").__file__).resolve().parent
FSIO = str(PACKAGE / "fsio.py")
#: audit events that open, create, change or remove a file (listing a folder is not reading a file)
FILE_EVENTS = frozenset({"open", "os.rename", "os.remove", "os.rmdir", "os.mkdir", "os.truncate", "os.chmod",
                         "os.chown", "os.utime", "os.link", "os.symlink", "os.chflags", "os.lchflags", "os.lchmod",
                         "os.mkfifo", "os.mknod", "shutil.rmtree", "shutil.copyfile", "shutil.copymode",
                         "shutil.copystat", "shutil.move", "shutil.copytree", "tempfile.mkstemp",
                         "tempfile.mkdtemp", "sqlite3.connect", "mmap.__new__"})
_LIB = tuple(dict.fromkeys(os.path.realpath(p) for p in (sys.prefix, sys.base_prefix, sys.exec_prefix)))
#: the OS's own files: devices and the kernel's virtual file systems, never a user's file
_OS_FILES = ("/dev/", "/proc/", "/sys/")
#: the import system (frozen or not): its file events (reading a module, writing its bytecode cache, which opens the
#: cache file by descriptor) are an import, not the package's file access
_IMPORT_SYSTEM = frozenset({"_frozen_importlib", "_frozen_importlib_external", "importlib._bootstrap",
                            "importlib._bootstrap_external", "zipimport"})
#: file events found so far (the autouse fixture below fails the test that made one)
AUDIT: list[str] = []


def _not_a_user_file(path: object) -> bool:
    """A path that is not a user's file: Python's own install (imports, the standard library, site-packages), this
    package's own code and data, devices (/dev/null for a child's stdin) and the OS's own virtual files (/proc, /sys:
    a library reading /proc/self/mountinfo or a cgroup limit on Linux)."""
    if isinstance(path, int):           # a descriptor: a pipe or device is no file; a regular file is (only fsio
        try:                            # may open one)
            return not stat.S_ISREG(os.fstat(path).st_mode)
        except OSError:
            return True
    try:
        q = os.path.realpath(os.fsdecode(path)) if os.path.isabs(os.fsdecode(path)) else None
    except (TypeError, ValueError):
        return False
    return q is not None and (q.startswith(_LIB) or q.startswith(str(PACKAGE) + os.sep) or q.startswith(_OS_FILES))


def _audit(event: str, args: tuple) -> None:
    if event not in FILE_EVENTS or (args and _not_a_user_file(args[0])):
        return
    f = sys._getframe(1)
    while f is not None:                # the nearest caller that is not library code decides
        fn = f.f_code.co_filename
        if not (fn.startswith("<") or os.path.realpath(fn).startswith(_LIB)):
            break
        if f.f_globals.get("__name__") in _IMPORT_SYSTEM:
            return                      # an import (a lazy one, e.g. a codec's module at its first decode)
        f = f.f_back
    if f is None:
        return
    fn = os.path.realpath(f.f_code.co_filename)
    if fn.startswith(str(PACKAGE) + os.sep) and fn != FSIO:
        AUDIT.append(f"{event} {str(args[0])[:120] if args else ''} from {Path(fn).name}:{f.f_lineno}")


sys.addaudithook(_audit)                # for the whole run (an audit hook cannot be removed)


@pytest.fixture(autouse=True)
def no_file_access_outside_fsio():
    """Fails any test during which package code other than fsio.py opened, created, changed or removed a file
    (seen at run time by the audit hook, whatever the spelling: open, os.open, io.FileIO, getattr(os, "open"),
    a library given a path, ...)."""
    AUDIT.clear()
    yield
    found, AUDIT[:] = list(AUDIT), []
    assert found == [], "file access outside fsio.py:\n" + "\n".join(found[:20])

#: a stand-in for the engine's extraction runner: reads --docs, writes one output per document whose single edge
#: is the first sentence's first two capitalised words, and the --docs-results file. No model, no engine.
#: KGSPIN_FAKE_RC in its environment sets every document's exit code (3 = degraded); it writes the NAMES of the
#: environment variables it was given to env-names.json beside its outputs.
FAKE_RUNNER = r'''
import argparse, json, os, re, sys, time
from pathlib import Path
ap = argparse.ArgumentParser()
for f in ("--docs", "--native", "--flow", "--out", "--docs-results", "--genre"):
    ap.add_argument(f)
ap.add_argument("--flow-dir", action="append")
ap.add_argument("--allow-model-download", action="store_true")
a = ap.parse_args()
rc = int(os.environ.get("KGSPIN_FAKE_RC", "0"))
Path(a.out).mkdir(parents=True, exist_ok=True)
(Path(a.out) / "env-names.json").write_text(json.dumps(sorted(os.environ)))
docs = json.loads(Path(a.docs).read_text())
results = []
for i, d in enumerate(docs, 1):
    text = Path(d["path"]).read_text()
    names = re.findall(r"[A-Z][a-z]+", text)[:2] or ["A", "B"]
    end = text.find(".") + 1 or len(text)
    out = {"flow": a.flow, "flow_sha256": "f" * 16, "elapsed_s": 0.1,
           "admitted_entities": [{"surface": n, "object_id": "x:" + n.lower(), "verdict": "typed:COMPANY",
                                  "span": [text.find(n), text.find(n) + len(n)]} for n in names],
           "relationships": [{"subject": "x:" + names[0].lower(), "predicate": "competes_with",
                              "object": "x:" + names[-1].lower(), "confidence": 0.5 + i / 100,
                              "evidence": text[:end],
                              "evidence_offsets": {"char_start": 0, "char_end": end, "surface_start": 0,
                                                   "surface_end": end}}]}
    Path(d["out"]).mkdir(parents=True, exist_ok=True)
    (Path(d["out"]) / (d["doc"] + "-output.json")).write_text(json.dumps(out))
    results.append({"doc": d["doc"], "rc": rc})
    print(f"[docs] {i}/{len(docs)} {d['doc']}: rc={rc}", flush=True)
Path(a.docs_results).write_text(json.dumps({"rc": rc, "documents": results}))
'''


#: where the models are, read before any test points HOME at a temporary folder (the slow tests read them there,
#: offline; nothing is written to it)
MODEL_HOME = os.environ.get("HF_HOME") or str(Path.home() / ".cache" / "huggingface")
#: and kgspin's data folder (it keeps the checked copy of the spaCy archive the engine's preflight compares with)
DATA_ROOT = os.environ.get("KGSPIN_DATA_ROOT") or str(Path.home() / "kgspin-data")


@pytest.fixture
def real_models(monkeypatch) -> None:
    """For the slow tests that run the engine: the model cache of the user running the suite (HOME is a temporary
    folder in every test, so without this the models are never found and the slow tests skip)."""
    monkeypatch.setenv("HF_HOME", MODEL_HOME)
    monkeypatch.setenv("KGSPIN_DATA_ROOT", DATA_ROOT)


@pytest.fixture(autouse=True)
def private_state(tmp_path_factory, monkeypatch) -> Path:
    """Every test keeps the user's key in a fresh state folder of its own, outside the test's allowed folder (and
    never in the real home folder): XDG_STATE_HOME and HOME point into pytest's temporary folders."""
    base = tmp_path_factory.mktemp("state-home")
    monkeypatch.setenv("HOME", str(base))
    monkeypatch.setenv("XDG_STATE_HOME", str(base / "state"))
    return base / "state" / "kgspin-mcp"


@pytest.fixture
def workdir(tmp_path: Path) -> Path:
    docs = tmp_path / "documents"
    docs.mkdir()
    for f in sorted(EXAMPLES.glob("*.txt")):
        (docs / f.name).write_text(f.read_text(encoding="utf-8"), encoding="utf-8")
    return tmp_path


@pytest.fixture
def state(workdir: Path) -> ServerState:
    policy = PathPolicy([workdir], workdir / "out", readonly_roots=shipped_roots())
    policy.output_dir.mkdir()
    policy.out.ready()                  # as the server does at start: the key, and the folder's signed marker
    return ServerState(policy=policy, catalog=Catalog(policy), store=RunStore(policy.output_dir),
                       limits=Limits(), allow_model_download=False)


@pytest.fixture
def fake_runner(tmp_path: Path, monkeypatch) -> Path:
    script = tmp_path / "fake_runner.py"
    script.write_text(FAKE_RUNNER)
    monkeypatch.setattr("kgspin_mcp.runs.runner_path", lambda: script)
    return script


def structured(result) -> dict:
    """The dict a FastMCP tool returned (call_tool gives (content, structured) for dict-returning tools, and the
    CallToolResult itself for a tool that builds one)."""
    if isinstance(result, CallToolResult):
        if result.isError:
            return {"error": result.content[0].text}
        return {**result.structuredContent, "_text": result.content[0].text}
    content, data = result if isinstance(result, tuple) else (result, None)
    if isinstance(data, dict):
        return data.get("result", data) if set(data) == {"result"} else data
    return json.loads(content[0].text)


def view_of(r: dict) -> dict:
    """The view data of a render_view result, read from the saved page's data block (a host without MCP Apps gets
    no view data in the result, only the path), checked against the result's view_sha256."""
    import hashlib
    import re
    assert "error" not in r, r
    page = Path(r["path"]).read_text(encoding="utf-8")
    m = re.search(r'<script type="application/json" id="kgspin-data" data-sha256="([0-9a-f]{64})">(.*?)</script>',
                  page, re.S)
    assert m and m.group(1) == r["view_sha256"] == hashlib.sha256(m.group(2).encode()).hexdigest()
    return json.loads(m.group(2))


assert sys.version_info >= (3, 11)
