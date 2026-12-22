"""Turning the paths a chat names (files, folders, glob patterns) into a checked list of documents, and the
server's documents folder.

The engine's extraction runner reads plain text (UTF-8). Files whose suffix marks plain text are read as they are.
HTML files (and PDF files, when the optional PDF extra is installed) are converted locally (:mod:`kgspin_mcp.convert`)
into a text file in the documents folder, ``<output dir>/documents``, and the run is over that text. Other formats
(Word, spreadsheets, ...) are refused with a message that says to convert them to text first. Document content is
only ever read as text and handed to the engine; it is never executed or interpreted.

The documents folder also holds the texts the assistant hands over with ``add_document``. Each file the server
writes there has a provenance record (how it got there: the source URL the assistant reported, or the original file
of a conversion) in the hidden ``.provenance`` folder beside it; parts of a text still being added wait in the hidden
``.pending`` folder, which no tool reads as a document.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from kgspin_mcp import convert as CV
from kgspin_mcp.fsio import FileRefused
from kgspin_mcp.paths import (
    DOCUMENTS_DIR,
    EXCLUDED_NOTE,
    PathPolicy,
    PathRefused,
    excluded_folder,
    is_skipped_dir,
    shown,
)

#: suffixes read as plain UTF-8 text (Markdown is read as text, its markup included)
TEXT_SUFFIXES = (".txt", ".text", ".md")
#: suffixes converted locally to text (PDF only with the optional PDF extra)
CONVERTED_SUFFIXES = CV.HTML_SUFFIXES + CV.PDF_SUFFIXES
#: suffixes refused with a "convert to text first" message
CONVERT_FIRST = {
    ".doc": "Word", ".docx": "Word", ".odt": "OpenDocument", ".rtf": "RTF",
    ".xml": "XML", ".xlsx": "spreadsheet", ".xls": "spreadsheet",
    ".csv": "CSV", ".pptx": "slides", ".ppt": "slides", ".epub": "e-book", ".json": "JSON",
}
PROVENANCE_DIR = ".provenance"
PENDING_DIR = ".pending"
#: longest document name add_document takes
MAX_NAME_CHARS = 120
#: a glob stops expanding after visiting this many folder entries per allowed document (--max-files), and lists at
#: most this many skip notes
GLOB_ENTRIES_PER_FILE = 10
MAX_NOTES = 20
#: the largest provenance record or pending-parts record read back from the documents folder
RECORD_CAP = 1_000_000


class DocumentsRefused(ValueError):
    """The request names no usable document, or breaks a size or count cap."""


@dataclass(frozen=True)
class Limits:
    max_files: int = 200
    max_file_bytes: int = 5_000_000
    max_total_bytes: int = 50_000_000


@dataclass(frozen=True)
class Document:
    path: Path
    label: str          # unique per request: the engine names its output files after it
    size: int
    sha256: str
    #: how a file in the documents folder got there (source URL, or the original file of a conversion); None for
    #: any other file
    provenance: dict | None = field(default=None, compare=False, hash=False)
    #: the bytes read (once) when the document was checked: the tools and the engine use these, never the path
    data: bytes = field(default=b"", compare=False, hash=False, repr=False)

    @property
    def text(self) -> str:
        return self.data.decode("utf-8")

    def as_dict(self) -> dict:
        return {"path": str(self.path), "label": self.label, "bytes": self.size, "sha256": self.sha256,
                **({"provenance": self.provenance} if self.provenance else {})}


def _label(stem: str) -> str:
    """A document's label: its file stem in one spelling whatever the Unicode form (NFKD with the combining marks
    dropped, so "café" written either way is "cafe"), then a slug."""
    flat = "".join(c for c in unicodedata.normalize("NFKD", stem) if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9._-]+", "-", flat.lower()).strip("-.")
    return s or "document"


def _is_glob(s: str) -> bool:
    return any(c in s for c in "*?[")


READ_SUFFIXES = TEXT_SUFFIXES + CONVERTED_SUFFIXES


class _Budget:
    """How many folder entries one request's globs and walks may visit, and the notes they may keep."""

    def __init__(self, limits: Limits) -> None:
        self.left = max(1000, GLOB_ENTRIES_PER_FILE * limits.max_files)
        self.cap = self.left

    def spend(self, n: int, said: str) -> None:
        self.left -= n
        if self.left < 0:
            raise DocumentsRefused(f"{shown(said, 80)} reaches more than {self.cap} folder entries; name a "
                                   "narrower folder or pattern")


def _into(here: Path, name: str, output_dir: Path) -> bool:
    """Whether a walk or a glob may go from folder ``here`` into its sub-folder ``name``: not an excluded folder,
    and inside the server's output folder only its documents folder (the output folder also holds reports,
    which are HTML)."""
    if is_skipped_dir(name):
        return False
    return here.resolve() != output_dir or name == DOCUMENTS_DIR


def _walk_text_files(folder: Path, recursive: bool, output_dir: Path, budget: _Budget, said: str) -> list[Path]:
    """The readable files of ``folder``. A walk never follows a folder link, and never descends into the server's
    output folder except its documents folder."""
    found: list[Path] = []
    if not recursive:
        entries = _entries(folder)
        budget.spend(len(entries), said)
        return [Path(e.path) for e in entries if e.is_file(follow_symlinks=False)
                and Path(e.name).suffix.lower() in READ_SUFFIXES]
    for dirpath, dirnames, filenames in os.walk(folder, followlinks=False):
        here = Path(dirpath)
        budget.spend(len(dirnames) + len(filenames), said)
        dirnames[:] = sorted(d for d in dirnames if _into(here, d, output_dir))
        found += [here / f for f in sorted(filenames) if Path(f).suffix.lower() in READ_SUFFIXES]
    return found


def _entries(d: Path) -> list[os.DirEntry]:
    try:
        with os.scandir(d) as it:
            return sorted(it, key=lambda e: e.name)
    except OSError:
        return []


def _expand_glob(raw: str, policy: PathPolicy, budget: _Budget) -> tuple[list[tuple[Path, str]], list[str]]:
    """The files a glob pattern names, each with the text to show for it (the caller's pattern text up to its first
    wildcard, then the matched names). The pattern's fixed prefix (every folder before the first part holding
    ``*``, ``?`` or ``[``) goes through the path check FIRST: a prefix outside the allowed folders is refused
    before any folder is read. Below the prefix the expansion reads only real folders (never a folder link), skips
    hidden, tool-output and answer-data folders, does not match hidden names unless the pattern part starts with a
    dot (as glob does), and refuses ``..``; so it never lists a folder outside the allowed roots. ``**`` matches
    any depth of folders (repeated ``**`` parts count as one), and the expansion stops, refused, past the request's
    entry budget. Returns the matches and one note per excluded folder it did not enter."""
    parts = Path(os.path.expanduser(raw)).parts
    i = next(n for n, part in enumerate(parts) if _is_glob(part))
    rest = tuple(p for k, p in enumerate(parts[i:]) if not (p == "**" and k and parts[i + k - 1] == "**"))
    if ".." in rest:
        raise PathRefused(f"{shown(raw)}: '..' after a wildcard is not allowed; put the folder before the wildcard")
    raw_parts = Path(raw).parts
    prefix_text = str(Path(*raw_parts[:len(raw_parts) - len(rest)])) if len(raw_parts) > len(rest) else "."
    prefix = Path(*parts[:i]) if i else Path(".")
    start = policy.source(prefix, as_given=raw)
    out: list[tuple[Path, str]] = []
    notes: list[str] = []

    def enter(d: Path, e: os.DirEntry, names: tuple[str, ...]) -> bool:
        """Whether a wildcard may descend into ``e`` (in folder ``d``): a real folder (not a link), not hidden,
        tool-output or answer data (noted when it would have matched), and not the server's output folder (its
        documents folder excepted)."""
        if not e.is_dir(follow_symlinks=False) or e.name.startswith("."):
            return False
        why = excluded_folder(e.name)
        if why and not why.startswith("a hidden") and why != "a tool output folder":
            notes.append(f"{shown(os.path.join(prefix_text, *names, e.name))}: skipped, {why}; {EXCLUDED_NOTE}")
        return why is None and _into(d, e.name, policy.output_dir)

    def listing(d: Path) -> list[os.DirEntry]:
        entries = _entries(d)
        budget.spend(len(entries), raw)
        return entries

    def visit(d: Path, k: int, names: tuple[str, ...]) -> None:
        if k == len(rest):
            out.append((d, os.path.join(prefix_text, *names)))
            return
        c = rest[k]
        if c == "**":
            visit(d, k + 1, names)
            for e in listing(d):
                if enter(d, e, names):
                    visit(Path(e.path), k, names + (e.name,))
            return
        last = k + 1 == len(rest)
        if not _is_glob(c):
            nxt = d / c
            if last and os.path.lexists(nxt):
                out.append((nxt, os.path.join(prefix_text, *names, c)))
            elif not last and nxt.is_dir() and not nxt.is_symlink() and _into(d, c, policy.output_dir):
                visit(nxt, k + 1, names + (c,))
            return
        for e in listing(d):
            if (e.name.startswith(".") and not c.startswith(".")) or not fnmatch.fnmatchcase(e.name, c):
                continue
            if last:
                out.append((Path(e.path), os.path.join(prefix_text, *names, e.name)))
            elif enter(d, e, names):
                visit(Path(e.path), k + 1, names + (e.name,))

    if start.is_dir():
        visit(start, 0, ())
    return out, notes


# ---------------------------------------------------------------------------------------------- documents folder
def documents_dir(policy: PathPolicy) -> Path:
    """``<output dir>/documents``, created on first use (readable by its owner alone, like the output folder). It is
    the one part of the output folder the tools read as documents."""
    return policy.out.mkdirs(policy.documents_dir)


def safe_name(name: str) -> str:
    """The file stem a document ``name`` is saved under. One rule: the name may not hold a path separator, start
    with a dot or name an excluded folder (a hidden folder, a tool output folder, or one with the whole word gold,
    holdout or sealed); a trailing ``.txt`` is dropped; the rest becomes a slug of lower-case letters, digits, dots,
    hyphens and underscores (other runs of characters become one hyphen)."""
    raw = str(name or "").strip()
    if not raw:
        raise DocumentsRefused("name is required: a short name for the document, e.g. 'acme-10k-2025'")
    if any(c in raw for c in "/\\\x00") or raw.startswith("."):
        raise DocumentsRefused(f"{raw!r}: a document name may not hold a path separator or start with a dot; give "
                               "a plain name such as 'acme-10k-2025'")
    if raw.lower().endswith(".txt"):
        raw = raw[:-4]
    if len(raw) > MAX_NAME_CHARS:
        raise DocumentsRefused(f"a document name is at most {MAX_NAME_CHARS} characters; this one has {len(raw)}")
    slug = re.sub(r"[^a-z0-9._-]+", "-", raw.lower()).strip("-.")
    if not slug:
        raise DocumentsRefused(f"{name!r}: no letters or digits to name the file by")
    why = excluded_folder(slug)
    if why:
        raise DocumentsRefused(f"{name!r}: the name would be {why}, which the tools never read as a document; "
                               "choose another name")
    return slug


def _provenance_file(path: Path) -> Path:
    return path.parent / PROVENANCE_DIR / (path.name + ".json")


def _json_record(policy: PathPolicy, f: Path) -> dict | None:
    """A small JSON record the server wrote (signed) in its documents folder, read back as data: None when absent,
    not signed with the user's key, or not a JSON object."""
    if not policy.out.is_file(f):
        return None
    try:
        rec = json.loads(policy.out.read_signed(f, RECORD_CAP))
    except (OSError, ValueError, FileRefused):
        return None
    return rec if isinstance(rec, dict) else None


def read_provenance(policy: PathPolicy, path: Path, sha256: str) -> dict | None:
    """The provenance record of a file the server wrote in its documents folder, when the record is there and
    still describes the file's current content (same sha256); otherwise None (a record that no longer matches is
    not shown: a wrong provenance is worse than none)."""
    if path.parent != policy.documents_dir:
        return None
    rec = _json_record(policy, _provenance_file(path))
    return rec if rec is not None and rec.get("sha256") == sha256 else None


def _saved_bytes(policy: PathPolicy, limits: Limits, target: Path) -> bytes | None:
    """The bytes of a file already in the documents folder (read as a document is), or None when there is none."""
    if not os.path.lexists(target):
        return None
    return policy.read(target, limits.max_file_bytes, as_given=target.name)[1]


def save_text(policy: PathPolicy, limits: Limits, stem: str, text: str, provenance: dict,
              replace: bool = False) -> tuple[Path, str]:
    """Save ``text`` as ``<documents folder>/<stem>.txt`` with its provenance record. Returns the path and how:
    ``saved`` (new), ``unchanged`` (the same text was already there: nothing is written) or ``replaced`` (a
    different text was there and ``replace`` was true). A different text under the same name is refused otherwise,
    and ``replace`` overwrites only a file this server wrote: one whose provenance record (the documents folder's
    manifest of what the server saved) matches its current content. A file put there by anyone else is never
    replaced."""
    data = text.encode("utf-8")
    if "\x00" in text:
        raise DocumentsRefused("the text contains NUL characters, so it is not plain text")
    if len(data) > limits.max_file_bytes:
        raise DocumentsRefused(f"{len(data)} bytes is over the per-file cap of {limits.max_file_bytes} bytes "
                               "(--max-file-bytes); split the document or raise the cap")
    target = documents_dir(policy) / f"{stem}.txt"
    sha = hashlib.sha256(data).hexdigest()
    rec = {**provenance, "sha256": sha, "bytes": len(data)}
    how = "saved"
    old = _saved_bytes(policy, limits, target)
    if old is not None:
        if old == data:
            if read_provenance(policy, target, sha) != rec:
                policy.out.write_signed(_provenance_file(target),
                                        (json.dumps(rec, indent=1, sort_keys=True) + "\n").encode())
            return target, "unchanged"
        old_sha = hashlib.sha256(old).hexdigest()
        if read_provenance(policy, target, old_sha) is None:
            raise DocumentsRefused(f"{target.name} is already in the documents folder and this server did not "
                                   "write it (no provenance record matches its content), so it is never replaced; "
                                   "choose another name")
        if not replace:
            raise DocumentsRefused(f"a different text is already saved as {target.name} "
                                   f"(sha256 {old_sha[:12]}); choose another name, or pass "
                                   "replace=true to overwrite it")
        how = "replaced"
    policy.out.write(target, data)
    policy.out.write_signed(_provenance_file(target), (json.dumps(rec, indent=1, sort_keys=True) + "\n").encode())
    return target, how


def _converted(policy: PathPolicy, limits: Limits, p: Path, data: bytes) -> tuple[Path, bytes]:
    """The text file the conversion of ``p`` (whose bytes are ``data``) is saved as, and its bytes: converted once,
    then reused while the original's sha256 and the converter are the same."""
    suffix = p.suffix.lower()
    orig_sha = hashlib.sha256(data).hexdigest()
    stem = f"{_label(p.stem)}-{suffix.lstrip('.')}-{orig_sha[:8]}"
    conv = CV.converter(suffix)
    prov = {"how": "converted", "original_path": str(p), "original_sha256": orig_sha, "original_bytes": len(data),
            "converter": conv, "note": CV.CONVERTED_NOTE}
    target = policy.documents_dir / f"{stem}.txt"
    cur = _saved_bytes(policy, limits, target) if policy.out.is_file(target) else None
    if cur is not None:
        rec = read_provenance(policy, target, hashlib.sha256(cur).hexdigest())
        if rec and rec.get("original_sha256") == orig_sha and rec.get("converter") == conv:
            return target, cur
    text = CV.convert(suffix, data, max_chars=limits.max_file_bytes)
    target, _ = save_text(policy, limits, stem, text, prov, replace=True)
    return target, text.encode("utf-8")


def add_part(policy: PathPolicy, limits: Limits, name: str, text: str, part: int, final: bool,
             source_url: str | None, replace: bool, accept: Callable[[str], object] | None = None) -> dict:
    """Add the text an assistant hands over, in one call or in numbered parts. Part 1 starts the document (any
    unfinished earlier parts of the same name are dropped); each next part must carry the next number; repeating the
    last part with the same text changes nothing (a retried call is not added twice). Until the part with
    ``final=true`` arrives, the parts wait in the hidden pending folder, which no tool reads; then the whole text is
    saved with :func:`save_text`. ``source_url`` is recorded as provenance only: it is never fetched.

    All or nothing: ``accept`` (when given) is called with the whole text BEFORE anything of the final part is
    saved; when it raises, nothing is saved by this call (the parts waiting before it stay waiting). Its return
    value is in the answer as ``accepted``."""
    stem = safe_name(name)
    if not isinstance(part, int) or part < 1:
        raise DocumentsRefused("part counts from 1")
    url = (source_url or "").strip() or None
    pend = documents_dir(policy) / PENDING_DIR
    ptext, pmeta = pend / f"{stem}.txt", pend / f"{stem}.json"
    meta = _json_record(policy, pmeta)
    if meta is not None and not (isinstance(meta.get("parts"), list)
                                 and all(isinstance(x, str) for x in meta["parts"])):
        meta = None
    chunk = text.encode("utf-8")
    chunk_sha = hashlib.sha256(chunk).hexdigest()
    if part == 1:
        if meta and meta.get("parts") == [chunk_sha] and not final:
            return _pending_answer(stem, meta, "unchanged")
        meta, body = {"parts": [], "source_url": url}, b""
    else:
        if not meta:
            saved = policy.documents_dir / f"{stem}.txt"
            raise DocumentsRefused(f"no part 1 of {stem!r} is waiting; start again with part=1"
                                   + (f" (a finished document is saved at {saved})" if saved.is_file() else ""))
        n = len(meta["parts"])
        if part == n and meta["parts"][-1] == chunk_sha and not final:
            return _pending_answer(stem, meta, "unchanged")
        if part != n + 1:
            raise DocumentsRefused(f"{stem!r} has {n} part(s) waiting; the next is part={n + 1} (or part=1 to start "
                                   "again)")
        if url and meta.get("source_url") and url != meta["source_url"]:
            raise DocumentsRefused(f"source_url differs from the one given with part 1 ({meta['source_url']})")
        body = policy.out.read(ptext, limits.max_file_bytes) if policy.out.is_file(ptext) else b""
        if hashlib.sha256(body).hexdigest() != meta.get("body_sha256"):
            raise DocumentsRefused(f"the parts of {stem!r} waiting so far do not match their record; start again "
                                   "with part=1")
    meta["source_url"] = meta.get("source_url") or url
    body += chunk
    if len(body) > limits.max_file_bytes:
        raise DocumentsRefused(f"{len(body)} bytes is over the per-file cap of {limits.max_file_bytes} bytes "
                               "(--max-file-bytes); split the document or raise the cap")
    meta["parts"].append(chunk_sha)
    if not final:
        meta["body_sha256"] = hashlib.sha256(body).hexdigest()
        policy.out.write(ptext, body)
        policy.out.write_signed(pmeta, json.dumps(meta).encode())
        return _pending_answer(stem, meta, "pending", len(body))
    whole = body.decode("utf-8")
    if not whole.strip():
        raise DocumentsRefused("the text is empty")
    accepted = accept(whole) if accept is not None else None
    prov = {"how": "add_document", "source_url": meta["source_url"], "parts": len(meta["parts"]),
            "note": "text handed over by the chat assistant; source_url is what the assistant reported, recorded "
                    "as given and never fetched by this server" if meta["source_url"] else
                    "text handed over by the chat assistant; no source URL was given"}
    path, how = save_text(policy, limits, stem, whole, prov, replace=replace)
    for f in (ptext, pmeta):
        policy.out.remove_file(f)
    return {"status": how, "path": str(path), "name": stem, "parts": len(meta["parts"]),
            "bytes": len(whole.encode("utf-8")), "sha256": hashlib.sha256(whole.encode("utf-8")).hexdigest(),
            "source_url": meta["source_url"], "accepted": accepted}


def _pending_answer(stem: str, meta: dict, how: str, size: int | None = None) -> dict:
    n = len(meta["parts"])
    return {"status": how if how == "unchanged" else "pending", "name": stem, "parts_received": n,
            **({"bytes_so_far": size} if size is not None else {}),
            "next": f"send part={n + 1} (final=true on the last part); the document is not readable until then"}


def _capped(notes: list[str]) -> list[str]:
    return notes if len(notes) <= MAX_NOTES else notes[:MAX_NOTES] + [f"... and {len(notes) - MAX_NOTES} more"]


def collect(paths: list[str], policy: PathPolicy, limits: Limits, recursive: bool = False) -> tuple[list[Document],
                                                                                                     list[str]]:
    """The documents the paths name, and one note per item skipped. Each file is read ONCE, by
    :meth:`PathPolicy.read`; the documents carry those bytes. Documents are taken in the order of their resolved
    paths (so their labels do not depend on the order the paths were given). Raises :class:`DocumentsRefused` (no
    usable document, a cap broken) or :class:`PathRefused` (a path outside the allowed roots)."""
    if not paths:
        raise DocumentsRefused("no paths given: name one or more files, folders or glob patterns (e.g. 'docs/*.txt')")
    candidates: list[tuple[Path, str]] = []        # (path, the text to show for it: what the caller wrote)
    notes: list[str] = []
    budget = _Budget(limits)
    for raw in paths:
        raw = str(raw).strip()
        if not raw:
            continue
        if _is_glob(raw):
            matches, skipped = _expand_glob(raw, policy, budget)
            notes += skipped
            if not matches:
                notes.append(f"{shown(raw)}: no file matches")
            candidates += matches
            continue
        p = policy.source(raw)      # an explicit path into an excluded folder is refused, not skipped
        if p.is_dir():
            files = _walk_text_files(p, recursive, policy.output_dir, budget, raw)
            if not files:
                notes.append(f"{shown(raw)}: no {'/'.join(READ_SUFFIXES)} files"
                             + ("" if recursive else " at its top level (pass recursive=true to look deeper)"))
            candidates += [(f, os.path.join(raw, os.path.relpath(f, p))) for f in files]
        elif os.path.lexists(p):
            candidates.append((p, raw))
        else:
            notes.append(f"{shown(raw)}: not found")
    checked: dict[Path, str] = {}
    for p, said in candidates:
        try:
            p = policy.source(p, as_given=said)     # a glob or walk can reach through a link: check what it names
        except PathRefused as exc:
            notes.append(str(exc))
            continue
        checked.setdefault(p, said)
    docs: list[Document] = []
    seen: set[Path] = set()
    labels: set[str] = set()
    total = 0
    for p, said in sorted(checked.items(), key=lambda kv: str(kv[0])):
        if p in seen:
            continue
        seen.add(p)
        suffix = p.suffix.lower()
        if suffix not in TEXT_SUFFIXES + CONVERTED_SUFFIXES:
            kind = CONVERT_FIRST.get(suffix)
            notes.append(f"{p.name}: {kind + ' is' if kind else 'this file type is'} not read by the engine; "
                         f"convert it to plain text (.txt, UTF-8) first" if kind or suffix else
                         f"{p.name}: no suffix; name plain-text files .txt")
            continue
        # one rule for every kind of file: its raw bytes are capped as they are read, and counted in the total
        try:
            p, data = policy.read(p, limits.max_file_bytes, as_given=said)
        except PathRefused as exc:
            notes.append(str(exc) + ("; split it or raise the cap (--max-file-bytes)" if "per-file cap" in str(exc)
                                     else ""))
            continue
        size = len(data)
        if total + size > limits.max_total_bytes:
            raise DocumentsRefused(f"the documents add up to more than {limits.max_total_bytes} bytes "
                                   f"(--max-total-bytes); run fewer at a time")
        total += size
        if suffix in CONVERTED_SUFFIXES:
            try:
                p, data = _converted(policy, limits, p, data)
            except (CV.ConversionRefused, DocumentsRefused, PathRefused) as exc:
                notes.append(f"{p.name}: {exc}")
                continue
            if p in seen:               # the converted text was also named directly
                continue
            seen.add(p)
            size = len(data)
        if b"\x00" in data:
            notes.append(f"{p.name}: contains NUL bytes, so it is not plain text; convert it to text first")
            continue
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            notes.append(f"{p.name}: not valid UTF-8; re-save it as UTF-8 text")
            continue
        sha = hashlib.sha256(data).hexdigest()
        provenance = read_provenance(policy, p, sha)
        converted = provenance is not None and provenance.get("how") == "converted"
        label = base = _label(Path(provenance["original_path"]).stem if converted else p.stem)
        n = 2
        while label in labels:
            label = f"{base}-{n}"
            n += 1
        labels.add(label)
        docs.append(Document(p, label, size, sha, provenance, data))
        if len(docs) > limits.max_files:
            raise DocumentsRefused(f"more than {limits.max_files} documents (--max-files); name a smaller set")
    if not docs:
        given = ", ".join(shown(x, 80) for x in paths[:5]) + (f" and {len(paths) - 5} more" if len(paths) > 5 else "")
        raise DocumentsRefused("no readable document in " + given
                               + (": " + "; ".join(_capped(notes)) if notes else ""))
    return docs, _capped(notes)
