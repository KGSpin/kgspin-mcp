"""Extraction runs: one engine process per run, outputs on disk, resumable by output path.

A run is keyed by what it was asked to do (the documents' contents, bundle, pipeline, document type, subject and LLM
settings), so asking again for the same thing finds the same run folder. The run id is an HMAC of that request
under a key derived from the user's key, which lives OUTSIDE every allowed folder (:func:`kgspin_mcp.fsio.load_key`).

The output folder is not trusted. Every run record and graph file is signed with the user's key when the server
writes it and verified on every read back; an unsigned or changed one is refused, never served (so nothing planted in
the output folder is shown as engine output). A verified record is still checked: it must name its own folder,
every document path in it goes through the same path check as a path a tool is given, and the document's bytes must
still have the sha256 recorded when it was checked, else the document is refused. What the signature does NOT cover:
the engine's own output files, which the engine process writes; the server reads them once, right after the process
it started has ended (stale ones are removed before it starts), and signs the graph it makes of them. A graph's
edges are not re-checked against the text when read back: the signature says the server wrote them.
The engine is given copies (in the run's ``input`` folder) of the exact bytes that were checked: of each document
and of the bundle.
The engine process is started detached
and writes its log to a file: a chat call that times out, or a server that restarts, loses nothing. Asking again
reattaches to a run still going, returns a finished run as it is, and re-runs only the documents that have no
output yet.

The engine is run through its own extraction runner (shipped inside kgspin-core), exactly as ``kgspin-quickstart``
runs it; this module adds no extraction behaviour.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from kgspin_mcp import graph as G
from kgspin_mcp.documents import Document
from kgspin_mcp.fsio import FileRefused, OutputDir, derive

#: the largest run record, engine output or graph file read back (bytes)
RECORD_CAP = 200_000_000
#: what to do about a run whose files are refused
REMAKE = ("To make the run again: call extract with the same arguments and force=true (an assistant-proposed run: "
          "check_proposals with start_over=true, then send the proposals again)")
#: how much of the runner log one read takes
LOG_CHUNK = 2_000_000

#: the run environment kgspin-quickstart uses: CPU inference, a fixed hash seed and thread count
RUN_ENV = {"KGSPIN_INFERENCE_BACKEND": "torch-cpu", "PYTHONHASHSEED": "0", "OMP_NUM_THREADS": "4",
           "MKL_NUM_THREADS": "4"}
#: set for the engine process unless model downloads were allowed: the model libraries then never reach the network
OFFLINE_ENV = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}
RC_MEANING = {0: "ok", 2: "refused before running", 3: "degraded (a model did not load; output is not reliable)",
              4: "the named subject (main_entity) was not found in the text", 5: "the engine raised an error"}
_DOCS_LINE = re.compile(r"^\[docs\] (\d+)/(\d+) (\S+): rc=(\d+)")
_PROBLEM = re.compile(r"(REFUSING|\[preflight\] FAIL|\[DEGRADED\]|\[REFUSED\]|Error:|Traceback|no flow file)")

Progress = Callable[[float, float | None, str], Awaitable[None]]


#: the variable NAMES every child process (the engine, the bundle linter and compiler, ps) may get from the server's
#: own environment; nothing else passes (no API key, no token)
CHILD_ENV_NAMES = ("PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR", "TZ")
#: the engine process also gets the names of the folders it keeps its data and models in
ENV_ALLOWLIST = CHILD_ENV_NAMES + ("KGSPIN_DATA_ROOT", "HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE",
                                   "TRANSFORMERS_CACHE", "SENTENCE_TRANSFORMERS_HOME", "TORCH_HOME",
                                   "XDG_CACHE_HOME")
OFFLINE_TEXT = "offline switches set (not enforced)"
DOWNLOAD_TEXT = "model download allowed"


def _allowed(name: str) -> bool:
    return name in ENV_ALLOWLIST


def child_env(base: dict | None = None) -> dict:
    """The environment of a helper process (the bundle linter and compiler, ps): the :data:`CHILD_ENV_NAMES` of
    ``base`` (default: the server's environment) and the model libraries' offline switches."""
    base = os.environ if base is None else base
    return {**{k: base[k] for k in CHILD_ENV_NAMES if k in base}, **OFFLINE_ENV}


def engine_env(base: dict, provider_variables: tuple[str, ...], allow_model_download: bool) -> dict:
    """The environment the engine process gets: the allowlisted variables of ``base``, plus exactly
    ``provider_variables`` (an LLM pipeline's provider key variables; none for any other pipeline), plus the run
    settings, plus the model libraries' offline switches unless model downloads were allowed."""
    env = {k: v for k, v in base.items() if _allowed(k) or k in provider_variables}
    return {**env, **RUN_ENV, **({} if allow_model_download else OFFLINE_ENV)}


def cost_and_network(kind: str, env: dict, provider_variables: tuple[str, ...], provider: str = "") -> dict:
    """What the server can truthfully record about a run's cost and network use, derived from the environment it
    actually gave the engine process (variable NAMES only, never values) and the pipeline's kind (whether its
    compiled steps include an LLM step). The engine's output does not count LLM calls, so for an LLM pipeline the
    count is not recorded rather than guessed."""
    keys = sorted(k for k in provider_variables if env.get(k))
    offline = all(env.get(k) == v for k, v in OFFLINE_ENV.items())
    switches = ", ".join(f"{k}={v}" for k, v in OFFLINE_ENV.items())
    allow = ", ".join(ENV_ALLOWLIST)
    out: dict[str, Any] = {"environment_names": sorted(env), "api_key_available_to_engine": bool(keys)}
    if kind == "llm":
        out.update({"llm_calls": None, "api_key_used": None,
                    "engine_network": "on: the engine sends document text to the LLM provider"
                                      + (f" ({provider})" if provider else ""),
                    "basis": {"environment": f"the engine process got only these variables of the server's "
                                             f"environment: {allow}, plus the provider key variable(s) "
                                             + (", ".join(keys) or "(none set)") + "; names are recorded, never "
                                             "values",
                              "llm_calls": "not recorded: the engine's output does not count its LLM calls; your "
                                           "provider's billing shows them",
                              "api_key_used": "the provider key variable(s) " + ", ".join(keys) + " were in the "
                                              "engine's environment; the engine does not record their use"
                                              if keys else "no provider key variable was in the engine's environment"}})
        return out
    out.update({"llm_calls": 0, "api_key_used": False,
                "engine_network": OFFLINE_TEXT if offline else DOWNLOAD_TEXT,
                "basis": {"environment": f"the engine process got only these variables of the server's environment: "
                                         f"{allow} (names are recorded, never values); no LLM provider key variable "
                                         "is among them",
                          "llm_calls": "the pipeline has no LLM step (its compiled steps checked against the engine's "
                                       "list of LLM steps) and the engine was given no LLM provider key",
                          "api_key_used": "no LLM provider key variable was in the environment the server gave the "
                                          "engine process",
                          "engine_network": (f"the server set the model libraries' offline switches ({switches}) for "
                                             "the engine process and calls no network itself; the libraries honour "
                                             "these switches, nothing enforces them: the server does not watch the "
                                             "process's traffic") if offline else
                                            "started with --allow-model-download: the engine may fetch missing "
                                            "models from their publishers"}})
    return out


#: the record of a run made by the server's own check of the assistant's proposals (no engine process)
IN_PROCESS_FACTS = {"engine_process": False, "engine_network": "no engine process",
                    "basis": {"engine_process": "no engine process ran: the server checked the assistant's "
                                                "proposals with the engine's evidence validator in its own process",
                              "llm_calls": "the proposals were written by the chat assistant; its model calls are "
                                           "the host's and are not counted here",
                              "engine_network": "the check reads the document and the bundle from disk only"}}


def process_started(pid: int) -> str | None:
    """The start time ``ps`` reports for ``pid`` (None when there is no such process): with the pid, it names one
    process, so a pid the system reused for another process is not taken for the run's."""
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True,
                             timeout=5, check=False, env=child_env(), stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return out or None


def installed_versions() -> dict[str, str]:
    import importlib.metadata as md
    out = {}
    for dist in ("kgspin-core", "kgspin-blueprint"):
        try:
            out[dist] = md.version(dist)
        except md.PackageNotFoundError:
            out[dist] = "not installed"
    return out


def base_run_id(run_id: str) -> str:
    """The run a determinism check's repeat belongs to: the run id without its ``-repeatN`` suffix."""
    return re.sub(r"-repeat\d+$", "", run_id)


def runner_path() -> Path:
    """The extraction runner inside the installed kgspin-core."""
    import kgspin_core
    return Path(kgspin_core.__file__).resolve().parent / "_scripts" / "run_extract.py"


@dataclass
class RunRequest:
    documents: list[Document]
    bundle: Path
    bundle_sha256: str
    pipeline: str
    flow_path: Path
    flow_dirs: list[Path]
    flow_sha256: str
    genre: Path | None
    kind: str                                   # "deterministic" | "llm"
    main_entity: str = ""
    main_entity_aliases: list[str] = field(default_factory=list)
    provider: str = ""
    model: str = ""
    upstream: str = ""
    repeat: str = ""                            # distinguishes the two runs of a determinism check
    #: the provider key variable names an LLM pipeline's provider needs; empty for any other pipeline
    provider_variables: tuple[str, ...] = ()
    #: what ran besides the request: kgspin-core and kgspin-blueprint versions, the document-type (genre) file's
    #: sha256 and the models the run loads (names and revisions, read without loading them)
    engine: dict = field(default_factory=dict)
    #: the bundle's bytes, read once when it was checked: the engine gets a copy of exactly these
    bundle_bytes: bytes = field(default=b"", repr=False)

    def key(self, secret: bytes) -> str:
        """The run id: the pipeline and an HMAC (under the run-id key) of everything the run depends on.
        The documents are listed by (label, sha256) in label order, so the order the paths were given changes
        nothing."""
        body = {"docs": sorted((d.label, d.sha256) for d in self.documents), "bundle": self.bundle_sha256,
                "pipeline": self.pipeline, "flow": self.flow_sha256,
                "genre": self.genre.name if self.genre else None, "main_entity": self.main_entity,
                "aliases": self.main_entity_aliases, "llm": [self.provider, self.model, self.upstream],
                "engine": self.engine}
        mac = hmac.new(secret, json.dumps(body, sort_keys=True, ensure_ascii=False).encode(), hashlib.sha256)
        return f"{self.pipeline}-{mac.hexdigest()[:16]}" + (f"-{self.repeat}" if self.repeat else "")


class RunRecordRefused(ValueError):
    """A run folder or record the server will not use (not one it wrote, or changed since)."""


class RunStore:
    """Run folders under ``<output dir>/runs``."""

    def __init__(self, output_dir: Path, python: str | None = None, allow_model_download: bool = False,
                 state_dir: Path | None = None) -> None:
        self.root = Path(output_dir) / "runs"
        self.python = python or sys.executable
        self.allow_model_download = allow_model_download
        self._procs: dict[str, subprocess.Popen] = {}
        #: THE writer of the output folder (the server's state replaces it with the policy's own)
        self.out = OutputDir(Path(output_dir), state_dir)
        #: ``(path, sha256) -> text``: a document named in a run record, read through the server's path check
        #: and refused unless its bytes still have that sha256 (set by the server's state)
        self.read_document: Callable[[str, str], str] | None = None
        self._secret: bytes | None = None

    # ------------------------------------------------------------------------------------------ layout
    def secret(self) -> bytes:
        """The run-id key: derived from the user's key (kept outside every allowed folder)."""
        if self._secret is None:
            self._secret = derive(self.out.key(), "run-id")
        return self._secret

    def dir(self, run_id: str) -> Path:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", run_id or "") or ".." in run_id or len(run_id) > 120:
            raise ValueError(f"not a run id: {str(run_id)[:120]!r}")
        return self.root / run_id

    def read_json(self, path: Path, what: str, signed: bool = True) -> Any:
        """A JSON file of the output folder: one the server signed (``signed``: refused unless its signature
        verifies), or the engine's own output, read once right after its process ended."""
        try:
            raw = self.out.read_signed(path, RECORD_CAP) if signed else self.out.read(path, RECORD_CAP)
            return json.loads(raw)
        except FileRefused as exc:
            raise RunRecordRefused(f"{what}: {exc}") from None
        except ValueError:
            raise RunRecordRefused(f"{what} is not JSON") from None

    def manifest(self, run_id: str) -> dict:
        f = self.dir(run_id) / "run.json"
        if not self.out.is_file(f):
            raise KeyError(f"no run {run_id!r} in the output folder; list_runs shows the runs there")
        m = self.read_json(f, f"the record of run {run_id}")
        docs = m.get("documents") if isinstance(m, dict) else None
        if not (isinstance(m, dict) and m.get("run_id") == run_id and isinstance(docs, list)
                and all(isinstance(d, dict) and isinstance(d.get("path"), str) and isinstance(d.get("label"), str)
                        and isinstance(d.get("sha256"), str) for d in docs)
                and isinstance(m.get("documents_by_label", {}), dict)):
            raise RunRecordRefused(f"the record of run {run_id} is not one this server wrote (it does not name its "
                                   "own folder, or its documents are malformed); it is not used")
        return m

    def _save(self, run_id: str, m: dict) -> None:
        self.out.write_signed(self.dir(run_id) / "run.json",
                              (json.dumps(m, indent=1, ensure_ascii=False) + "\n").encode())

    def list(self) -> list[dict]:
        rows = []
        dirs = [(mt, name) for name, kind, mt in self.out.entries(self.root) if kind == "dir"]
        for _, name in sorted(dirs, reverse=True):
            try:
                m = self.manifest(name)
            except (KeyError, ValueError):
                continue
            rows.append({"run_id": name, "kind": m.get("kind"), "pipeline": m.get("pipeline"),
                         "status": self.status(name)["status"], "documents": len(m.get("documents", [])),
                         "created": m.get("created")})
        return rows

    def graphs(self, run_id: str, labels: list[str] | None = None) -> list[dict]:
        """The run's document graphs (only those of ``labels``, when given; the others are not read). Each is
        checked against the run record: it must be the graph of one of the run's documents, with the path and
        sha256 recorded for it."""
        gdir = self.dir(run_id) / "graphs"
        names = sorted(n for n, kind, _ in self.out.entries(gdir) if kind == "file" and n.endswith("-graph.json"))
        if labels is not None:
            want = {f"{lb}-graph.json" for lb in labels}
            names = [n for n in names if n in want]
        if not names:
            return []
        docs = {d["label"]: d for d in self.manifest(run_id)["documents"]}
        out = []
        for n in names:
            try:
                g = G.loads(self.out.read_signed(gdir / n, RECORD_CAP), n)
            except FileRefused as exc:
                raise RunRecordRefused(f"run {run_id}: {exc}. Nothing of this run is read. {REMAKE}") from None
            label = n[: -len("-graph.json")]
            rec = docs.get(label)
            if rec is None or g["document"]["label"] != label or g["document"].get("path", rec["path"]) != rec["path"] \
                    or g["document"]["sha256"] != rec["sha256"]:
                raise RunRecordRefused(f"run {run_id}: {n} does not match the run's record of its document. "
                                       f"Nothing of this run is read. {REMAKE}")
            g["document"]["path"] = rec["path"]         # the file holds no path: the signed record's
            out.append(g)
        return out

    def text(self, path: str, sha256: str) -> str:
        """A document named in a run record: through the server's path check, and refused unless its bytes still
        have ``sha256``."""
        if self.read_document is None:
            raise RunRecordRefused("this run store cannot read documents (no path check is attached)")
        return self.read_document(path, sha256)

    # ------------------------------------------------------------------------------------------ process
    def _alive(self, run_id: str, m: dict) -> bool:
        """Whether the run's engine process is still going: the process this server started, or else the recorded
        pid with the recorded start time (a pid without one, or with another, is not the run's)."""
        proc = self._procs.get(run_id)
        if proc is not None:
            return proc.poll() is None
        pid, started = m.get("pid"), m.get("pid_started")
        return bool(isinstance(pid, int) and pid > 1 and isinstance(started, str) and process_started(pid) == started)

    def status(self, run_id: str) -> dict:
        m = self.manifest(run_id)
        if m.get("status") == "running" and not self._alive(run_id, m):
            m = self._finish(run_id)
        return m

    def _command(self, req: RunRequest, run_dir: Path, docs_file: Path, bundle_copy: Path) -> list[str]:
        cmd = [self.python, str(runner_path()), "--docs", str(docs_file), "--native", str(bundle_copy),
               "--flow", req.pipeline, "--out", str(run_dir / "engine"),
               "--docs-results", str(run_dir / "results.json")]
        for d in req.flow_dirs:
            cmd += ["--flow-dir", str(d)]
        if req.genre is not None:
            cmd += ["--genre", str(req.genre)]
        for opt in ("provider", "model", "upstream"):
            if getattr(req, opt):
                cmd += [f"--{opt}", getattr(req, opt)]
        if self.allow_model_download:
            cmd.append("--allow-model-download")
        return cmd

    def start(self, req: RunRequest, force: bool = False) -> tuple[str, str]:
        """Start (or find) the run for ``req``. Returns ``(run_id, how)`` with ``how`` one of ``started``,
        ``resumed`` (only documents without output run), ``attached`` (already running) or ``reused`` (done)."""
        run_id = req.key(self.secret())
        run_dir = self.dir(run_id)
        has_record = self.out.is_file(run_dir / "run.json")
        if force and (has_record or os.path.lexists(run_dir)):
            m = self.manifest(run_id) if has_record else {}
            if m and self._alive(run_id, m):
                return run_id, "attached"
            self.out.remove_tree(run_dir)
            has_record = False
        if has_record:
            m = self.status(run_id)
            if m["status"] == "running":
                return run_id, "attached"
            done = {n for n, kind, _ in self.out.entries(run_dir / "graphs") if kind == "file"}
            todo = [d for d in req.documents if f"{d.label}-graph.json" not in done
                    or m["documents_by_label"].get(d.label, {}).get("status") != "ok"]   # degraded runs again
            if not todo:
                return run_id, "reused"
            how = "resumed"
        else:
            todo, how, m = list(req.documents), "started", None
        self.out.new_dir(run_dir)
        for sub in ("engine", "graphs", "input"):
            self.out.mkdirs(run_dir / sub)
        planted = self.out.links_below(run_dir)
        if planted:
            raise RunRecordRefused(f"run {run_id}: its folder holds links ({', '.join(planted[:3])}); the engine is "
                                   "never started over them (remove the folder, or run with force=true)")
        bundle_copy = self.out.write(run_dir / "input" / "bundle.compiled.json", req.bundle_bytes)
        entries = []
        for d in todo:
            copy = self.out.write(run_dir / "input" / f"{d.label}.txt", d.data)
            e: dict[str, Any] = {"doc": d.label, "path": str(copy), "out": str(run_dir / "engine")}
            if req.main_entity:
                e["main_entity"] = req.main_entity
                if req.main_entity_aliases:
                    e["main_entity_alias"] = list(req.main_entity_aliases)
            else:
                e["no_protagonist"] = True
            entries.append(e)
        docs_file = self.out.write(run_dir / "docs.json", json.dumps(entries, indent=1).encode())
        self.out.remove_file(run_dir / "results.json")
        for d in todo:                  # only what the engine process started now writes is read when it ends
            self.out.remove_file(run_dir / "engine" / f"{d.label}-output.json")
        env = engine_env(os.environ, req.provider_variables if req.kind == "llm" else (), self.allow_model_download)
        cmd = self._command(req, run_dir, docs_file, bundle_copy)
        log = self.out.open_append(run_dir / "runner.log")
        try:
            os.write(log, f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {how}: {len(todo)} document(s)\n".encode())
            proc = subprocess.Popen(cmd, cwd=str(run_dir), env=env, stdout=log, stderr=subprocess.STDOUT,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
        finally:
            os.close(log)
        self._procs[run_id] = proc
        prior = (m or {}).get("documents_by_label", {})
        manifest = {
            "run_id": run_id, "kind": req.kind, "pipeline": req.pipeline, "bundle": str(req.bundle),
            "bundle_sha256": req.bundle_sha256, "genre": req.genre.name.split(".")[0] if req.genre else None,
            "main_entity": req.main_entity or None, "llm": {k: getattr(req, k) or None
                                                           for k in ("provider", "model", "upstream")}
            if req.kind == "llm" else None,
            "created": (m or {}).get("created") or time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "started": time.time(), "status": "running", "pid": proc.pid, "pid_started": process_started(proc.pid),
            "how": how, "engine": req.engine,
            "documents": [d.as_dict() for d in req.documents],
            "cost_and_network": cost_and_network(req.kind, env, req.provider_variables, req.provider),
            "documents_by_label": {d.label: prior.get(d.label, {"status": "pending"}) for d in req.documents},
            "pending": [d.label for d in todo],
        }
        for d in todo:
            manifest["documents_by_label"][d.label] = {"status": "pending"}
        self._save(run_id, manifest)
        return run_id, how

    def cancel(self, run_id: str) -> dict:
        m = self.manifest(run_id)
        if self._alive(run_id, m):           # never signals a pid whose start time is not the run's
            try:
                os.killpg(m["pid"], signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
        return self.status(run_id)

    def _finish(self, run_id: str) -> dict:
        """Read what the engine wrote once its process has ended; write the document graphs. Each document's text
        is read again through the path check and must still have the sha256 recorded when the run started."""
        run_dir = self.dir(run_id)
        m = self.manifest(run_id)
        proc = self._procs.pop(run_id, None)
        rc = proc.returncode if proc is not None else None
        per_doc_rc: dict[str, Any] = {}
        results = run_dir / "results.json"
        if self.out.is_file(results):
            try:
                r = self.read_json(results, "the engine's results file", signed=False)
                rc = r.get("rc", rc) if isinstance(r, dict) else rc
                per_doc_rc = {d["doc"]: d["rc"] for d in (r.get("documents") or []) if isinstance(d, dict)
                              and "doc" in d and "rc" in d} if isinstance(r, dict) else {}
            except RunRecordRefused:
                per_doc_rc = {}
        kind = m.get("kind")
        problems = self.log_problems(run_id)
        pending = m.get("pending") if isinstance(m.get("pending"), list) else []
        for d in m["documents"]:
            label = d["label"]
            if label not in pending:
                continue
            out = run_dir / "engine" / f"{label}-output.json"
            doc_rc = per_doc_rc.get(label)
            row: dict[str, Any] = {"status": "failed"}
            if self.out.is_file(out) and doc_rc in (0, 3, None):
                try:
                    output = self.read_json(out, f"the engine output of {label}", signed=False)
                    if not isinstance(output, dict):
                        raise ValueError("the engine output is not a JSON object")
                    text = self.text(d["path"], d["sha256"])
                    g = G.from_engine_output(output, label, Path(d["path"]), text, kind)
                    gpath = self.out.write_signed(run_dir / "graphs" / f"{label}-graph.json", G.dumps(g))
                    row = {"status": "degraded" if doc_rc == 3 else "ok", "graph": str(gpath),
                           "engine_output": str(out), "entities": len(g["entities"]),
                           "relationships": len(g["edges"]), "content_sha256": g["content_sha256"],
                           "elapsed_s": output.get("elapsed_s")}
                    if doc_rc == 3:
                        row["warning"] = RC_MEANING[3]
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    row = {"status": "failed", "reason": f"could not use the engine output: {exc}"}
            else:
                row["reason"] = RC_MEANING.get(doc_rc, "the engine wrote no output for it") if doc_rc is not None \
                    else ("no output (see problems)" if problems else "no output")
                if doc_rc == 4:
                    row["hint"] = "run again without main_entity, or name the subject as the text writes it"
            m["documents_by_label"][label] = row
        m["status"] = "complete" if all(isinstance(v, dict) and v.get("status") in ("ok", "degraded")
                                        for v in m["documents_by_label"].values()) else "failed"
        m["exit_code"] = rc
        m["finished"] = time.time()
        m["pending"] = []
        if problems:
            m["problems"] = problems
        else:
            m.pop("problems", None)
        self._save(run_id, m)
        return m

    def _log_tail(self, run_id: str) -> str:
        log = self.dir(run_id) / "runner.log"
        if not self.out.is_file(log):
            return ""
        size = os.lstat(log).st_size
        try:
            data = self.out.read(log, LOG_CHUNK, offset=max(0, size - LOG_CHUNK), truncate=True)
        except FileRefused:
            return ""
        return data.decode("utf-8", "replace")

    def log_problems(self, run_id: str, limit: int = 12) -> list[str]:
        lines = self._log_tail(run_id).splitlines()
        # only the last attempt's lines
        start = max((i for i, ln in enumerate(lines) if ln.startswith("=== ")), default=0)
        hits = [ln.strip()[:500] for ln in lines[start:] if _PROBLEM.search(ln)]
        return hits[-limit:]

    async def wait(self, run_id: str, wait_seconds: float, progress: Progress | None = None) -> dict:
        """Wait up to ``wait_seconds`` for the run to end, reporting progress per finished document. Cancelling the
        wait (a chat call that times out) leaves the engine running."""
        deadline = time.monotonic() + max(0.0, wait_seconds)
        log = self.dir(run_id) / "runner.log"
        pos = os.lstat(log).st_size if self.out.is_file(log) else 0
        m = self.manifest(run_id)
        total = len(m.get("pending") or m["documents"])
        if progress:
            await progress(0, total, f"running {m['pipeline']} on {total} document(s); loading models")
        while True:
            m = self.status(run_id)
            if self.out.is_file(log):
                try:
                    chunk = self.out.read(log, LOG_CHUNK, offset=pos, truncate=True)
                except FileRefused:
                    chunk = b""
                pos += len(chunk)
                for ln in chunk.decode("utf-8", "replace").splitlines():
                    hit = _DOCS_LINE.match(ln)
                    if hit and progress:
                        await progress(float(hit.group(1)), float(hit.group(2)),
                                       f"{hit.group(3)} finished ({hit.group(1)} of {hit.group(2)})")
            if m["status"] != "running" or time.monotonic() >= deadline:
                return m
            await asyncio.sleep(0.5)
