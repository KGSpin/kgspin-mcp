"""What can run on this machine: bundles, pipelines (the engine calls them flows), document types (genres), and
for each pipeline whether it can run now.

Nothing here touches the network. Model availability is a local cache lookup (the engine's own preflight); LLM
availability is the engine's own provider check, which looks only at whether a key is present and a client package
is installed. No key value and no environment variable is ever returned.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from kgspin_mcp.paths import PathPolicy, PathRefused, is_skipped_dir, shown

#: the pipeline a chat gets when it asks for "the deterministic one" (the engine quickstart's choice)
DEFAULT_DETERMINISTIC_PIPELINE = "discovery_deep"
#: the document type (genre) used when none is named: the engine quickstart's choice for prose
DEFAULT_GENRE = "news_article"
#: the engine's first-run setup command: installs the pinned spaCy pipeline and fetches the models (once)
MODEL_SETUP_COMMAND = "kgspin-quickstart --allow-model-download"
SPACY_DIST = "en-core-web-sm"
COMPILED_SUFFIX = ".compiled.json"
#: the suffixes a bundle path may have: a source (.yaml) or a compiled bundle
BUNDLE_PATH_SUFFIXES = (".yaml", COMPILED_SUFFIX)
#: how deep a bundle scan descends below an allowed root or a --bundle-dir, and how many entries it visits at most
SCAN_DEPTH = 3
SCAN_MAX_ENTRIES = 20_000
#: the largest bundle, flow or document-type file read (bytes)
DATA_FILE_CAP = 100_000_000
#: compiled bundles kept loaded, by content (sha256)
VIEW_CACHE = 8


class CatalogError(ValueError):
    """An unknown bundle, pipeline or genre; the message lists the known ones."""


@dataclass(frozen=True)
class BundleRef:
    name: str
    path: Path
    origin: str            # "shipped example" or "user"

    def as_dict(self) -> dict:
        # ``name`` is the one way to name a bundle: every result names a bundle so, and every tool accepts it.
        # ``location`` says where the file is (shown, not an argument)
        return {"name": self.name, "origin": self.origin, "location": str(self.path)}


def blueprint():
    import kgspin_blueprint
    return kgspin_blueprint


def shipped_roots() -> list[Path]:
    """The read-only data folders installed with kgspin-blueprint (example bundles, flows, genres)."""
    try:
        return [blueprint().root()]
    except Exception:       # noqa: BLE001 - blueprint missing: nothing shipped to read
        return []


def _scan(root: Path, suffix: str) -> list[Path]:
    found: list[Path] = []
    visited = 0
    base_depth = len(root.parts)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        depth = len(Path(dirpath).parts) - base_depth
        dirnames[:] = sorted(d for d in dirnames if not is_skipped_dir(d)) if depth < SCAN_DEPTH else []
        visited += len(filenames) + len(dirnames)
        found += [Path(dirpath) / f for f in sorted(filenames) if f.endswith(suffix)]
        if visited > SCAN_MAX_ENTRIES:
            break
    return found


class Catalog:
    """Bundles, pipelines and genres known to this server."""

    def __init__(self, policy: PathPolicy, bundle_dirs: list[Path] | None = None,
                 flow_dirs: list[Path] | None = None) -> None:
        self.policy = policy
        self.bundle_dirs = [Path(d).resolve() for d in (bundle_dirs or [])]
        self.extra_flow_dirs = [Path(d).resolve() for d in (flow_dirs or [])]
        self._views: OrderedDict[str, Any] = OrderedDict()

    # ---------------------------------------------------------------------------------------------- reading
    def read(self, path: Path) -> tuple[bytes, str]:
        """A bundle, flow or document-type file's bytes and sha256, read once by the one reader
        (:meth:`PathPolicy.read`)."""
        _, data = self.policy.read(path, DATA_FILE_CAP, as_given=Path(path).name, data=True)
        return data, hashlib.sha256(data).hexdigest()

    def sha256(self, path: Path) -> str:
        return self.read(path)[1]

    def bundle(self, path: Path) -> tuple[Any, bytes, str]:
        """The engine's own reading of a compiled bundle (``NativeBundle`` over the bytes read once), with those
        bytes and their sha256; loaded bundles are kept by content."""
        data, sha = self.read(path)
        view = self._views.get(sha)
        if view is None:
            from kgspin_core.flow.native_bundle import NativeBundle
            try:
                parsed = json.loads(data)
            except (ValueError, UnicodeDecodeError) as exc:
                raise CatalogError(f"{Path(path).name}: not a compiled bundle: it cannot be read as JSON "
                                   f"({type(exc).__name__})") from None
            view = NativeBundle(parsed, source=Path(path).name)
            self._views[sha] = view
            while len(self._views) > VIEW_CACHE:
                self._views.popitem(last=False)
        else:
            self._views.move_to_end(sha)
        return view, data, sha

    def view(self, path: Path) -> Any:
        return self.bundle(path)[0]

    # ---------------------------------------------------------------------------------------------- bundles
    def bundles(self) -> list[BundleRef]:
        refs: list[BundleRef] = []
        seen: set[Path] = set()
        try:
            bp = blueprint()
            for name in bp.examples():
                p = bp.example_bundle(name).resolve()
                refs.append(BundleRef(name, p, "shipped example"))
                seen.add(p)
        except Exception:   # noqa: BLE001 - no blueprint installed: only user bundles
            pass
        for root in self.bundle_dirs + self.policy.allowed_roots:
            if not root.is_dir():
                continue
            for p in _scan(root, COMPILED_SUFFIX):
                try:
                    p = self.policy.source(p, data=True)   # a link to a bundle outside the folders: not offered
                except PathRefused:
                    continue
                if p in seen:
                    continue
                seen.add(p)
                refs.append(BundleRef(p.name[: -len(COMPILED_SUFFIX)], p, "user"))
        return refs

    def name_of(self, path: Path | str) -> str:
        """How every result names the bundle at ``path``: its listed name when that name resolves to this very
        file, else the path (a compiled bundle in the output folder, or one whose name another bundle has). Both
        are accepted back by :meth:`resolve_bundle`."""
        p = Path(str(path))
        for ref in self.bundles():
            if ref.path == p:
                return ref.name if self._first(ref.name) == p else str(p)
        return str(p)

    def _first(self, name: str) -> Path | None:
        return next((ref.path for ref in self.bundles() if ref.name == name), None)

    def resolve_bundle(self, bundle: str) -> Path:
        """A bundle named by its listed name (as every result names it) or by a path to a compiled bundle
        (``*.compiled.json``)."""
        bundle = str(bundle).strip()
        first = self._first(bundle)
        if first is not None:
            return first
        if bundle.startswith("<") and ">" in bundle:
            name = Path(bundle).name.removesuffix(COMPILED_SUFFIX)
            hint = f" ({name!r})" if self._first(name) is not None else ""
            raise CatalogError(f"{bundle!r} is how a result shows where a file is, not a bundle name: pass the "
                               f"bundle's name{hint} as list_bundles gives it")
        if bundle.endswith((".json", ".yaml", ".yml")) or os.sep in bundle:
            return self.bundle_path(bundle, (COMPILED_SUFFIX,))
        names = ", ".join(r.name for r in self.bundles())
        raise CatalogError(f"unknown bundle {bundle!r}; known: {names}. A path to a *.compiled.json works too.")

    def bundle_path(self, path: str, suffixes: tuple[str, ...] = BUNDLE_PATH_SUFFIXES) -> Path:
        """A bundle named by path: it must end in one of ``suffixes`` (checked before anything is read) and pass
        the server's one path check (:meth:`PathPolicy.source`)."""
        if not str(path).endswith(suffixes):
            hint = (" (a .yaml bundle source: compile it first with validate_bundle compile=true and pass the "
                    ".compiled.json it writes)" if str(path).endswith((".yaml", ".yml")) else "")
            raise CatalogError(f"{shown(path)}: a bundle path must end in {' or '.join(suffixes)}{hint}")
        p = self.policy.source(path, data=True)
        if not p.is_file():
            raise CatalogError(f"{shown(path)}: bundle file not found")
        return p

    # ---------------------------------------------------------------------------------------------- flows
    def flow_dirs(self) -> list[Path]:
        dirs = list(self.extra_flow_dirs)
        try:
            dirs.append(blueprint().flows_dir())
        except Exception:   # noqa: BLE001
            pass
        return dirs

    def flows(self) -> dict[str, Path]:
        out: dict[str, Path] = {}
        for d in self.flow_dirs():
            if d.is_dir():
                for f in sorted(d.glob("*.FLOW.yaml")):
                    out.setdefault(f.name[: -len(".FLOW.yaml")], f)
        return out

    def resolve_flow(self, name: str) -> Path:
        flows = self.flows()
        if name not in flows:
            raise CatalogError(f"unknown pipeline {name!r}; known: {', '.join(flows)}")
        return flows[name]

    # ---------------------------------------------------------------------------------------------- genres
    def genres(self) -> dict[str, Path]:
        try:
            bp = blueprint()
            return {g: bp.genre_path(g) for g in bp.genres()}
        except Exception:   # noqa: BLE001
            return {}

    def resolve_genre(self, name: str | None) -> Path | None:
        if name in (None, "", "none"):
            return None
        genres = self.genres()
        if name not in genres:
            raise CatalogError(f"unknown document type {name!r}; known: {', '.join(genres)} (or 'none')")
        return genres[name]


# -------------------------------------------------------------------------------------------- pipeline status
@lru_cache(maxsize=32)
def _flow_facts(flow_path: str) -> dict:
    from kgspin_core.flow.agentic_bindings import LLM_STEPS
    from kgspin_core.flow.compiler import compile_flow_file
    flow = compile_flow_file(Path(flow_path))
    steps = [s.capability.name for s in flow.steps]
    ident = flow.identity if isinstance(flow.identity, dict) else {}
    return {"steps": steps, "uses_llm": any(s in LLM_STEPS for s in steps),
            "display_name": ident.get("display_name"), "description": ident.get("description"),
            "version": ident.get("version")}


def spacy_status() -> dict:
    try:
        v = importlib.metadata.version(SPACY_DIST)
    except importlib.metadata.PackageNotFoundError:
        v = None
    return {"name": "en_core_web_sm", "required": "3.8.0", "installed": v, "ok": v == "3.8.0"}


def llm_backends() -> list[dict]:
    """Per LLM provider the engine's agentic pipelines can call: whether it is usable now and why not.
    Reports key NAMES only (never values)."""
    from kgspin_core.flow.agentic_bindings import ENV_PROVIDER_ORDER, provider_refusal
    rows = []
    for name, keys in ENV_PROVIDER_ORDER:
        refusal = provider_refusal(name)
        rows.append({"provider": name, "usable": refusal is None, "key_variable": " or ".join(keys),
                     **({"why_not": refusal} if refusal else {})})
    return rows


def provider_variables(provider: str, environ: Mapping[str, str]) -> tuple[str, ...]:
    """The NAMES of the key variables one LLM pipeline needs: those of ``provider``, or, when none is named, of the
    first provider in the engine's order whose key is set in ``environ`` (the provider the engine picks). Only these
    reach the engine process."""
    from kgspin_core.flow.agentic_bindings import ENV_PROVIDER_ORDER
    order = [(name, tuple(keys)) for name, keys in ENV_PROVIDER_ORDER]
    if provider:
        return next((keys for name, keys in order if name == provider), ())
    return next((keys for _, keys in order if any(environ.get(k) for k in keys)), ())


def pipeline_status(catalog: Catalog, flow_name: str, bundle_path: Path | None) -> dict:
    """Whether ``flow_name`` can run now (on ``bundle_path`` when given: the models a run loads depend on it)."""
    from kgspin_core.flow.compiler import compile_flow_file
    from kgspin_core.tools.model_loading import download_hint, models_for_run, preflight_models
    flow_path = catalog.resolve_flow(flow_name)
    facts = _flow_facts(str(flow_path))
    row: dict[str, Any] = {"pipeline": flow_name, "display_name": facts["display_name"],
                           "description": facts["description"],
                           "kind": "llm" if facts["uses_llm"] else "deterministic",
                           "same_graph_every_run": not facts["uses_llm"]}
    missing: list[str] = []
    models: list[dict] = []
    if bundle_path is not None:
        try:
            rows = preflight_models(models_for_run(compile_flow_file(flow_path), catalog.view(bundle_path)))
        except Exception as exc:  # noqa: BLE001 - reported, not raised: a listing must not fail on one bundle
            rows = []
            row["model_check_error"] = str(exc)
        for r in rows:
            models.append({"kind": r["kind"], "name": r["name"], "revision": r.get("revision"),
                           "downloaded": bool(r["cached"])})
            if not r["cached"]:
                missing.append(download_hint(r["name"], r.get("revision")))
    sp = spacy_status()
    models.append({"kind": "spacy", "name": sp["name"], "revision": sp["required"], "downloaded": sp["ok"]})
    row["models"] = models
    row["spacy_ready"] = sp["ok"]
    row["models_ready"] = not missing and sp["ok"]
    if facts["uses_llm"]:
        backends = llm_backends()
        usable = [b["provider"] for b in backends if b["usable"]]
        row["llm_providers_usable"] = usable
        row["runnable_now"] = bool(usable) and sp["ok"]
        if not usable:
            row["why_not"] = ("needs an LLM provider: set one provider's key in the server's environment and install "
                              "its client package (see list_pipelines -> llm_backends)")
    else:
        row["runnable_now"] = row["models_ready"]
    if not row["models_ready"]:
        row["setup_command"] = MODEL_SETUP_COMMAND
        if missing:
            row["per_model_commands"] = missing
    return row


def relationship_row(name: str, r: Any) -> dict:
    return {"relationship": name, "definition": r.definition, "subject_types": list(r.subject_types or ()),
            "object_types": list(r.object_types or ()), "directed": r.direction != "undirected"}


def bundle_summary(catalog: Catalog, path: Path, max_examples: int = 3) -> dict:
    """The schema a bundle declares: entity types, relationships, document subject settings, models."""
    b, _, sha = catalog.bundle(path)
    ident = b.identity
    types = [{"type": name, "model_category": spec.parent, "definition": spec.definition,
              "examples": list(spec.positive_examples or [])[:max_examples]}
             for name, spec in b.ontology.items()]
    rels = [relationship_row(name, r) for name, r in b.relationships.items()]
    prot = b.protagonist
    return {"bundle": catalog.name_of(path), "name": ident.name, "domain": ident.domain, "schema_version":
            ident.bundle_schema_version, "description": ident.description, "sha256": sha,
            "entity_types": types, "relationships": rels,
            "document_subject": {"declared_type": prot.declaration_type,
                                 "self_reference_words": list(prot.self_reference or ())},
            "note": "A document about one main subject (a company's own report, say) can name it with main_entity; "
                    "otherwise documents run with no subject."}
