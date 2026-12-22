"""Where the server may read and write.

Every path a tool receives goes through one check, :meth:`PathPolicy.source`: it is resolved (``~`` expanded,
symlinks followed) and must then lie inside one of the roots the operator allowed with ``--allow`` (required: the
server starts with none), with no hidden, tool-output or answer-data folder between that root and the path. Whether
the path lies inside a root is decided by file identity (device and inode, as ``os.path.samefile`` does), so on a
case-insensitive volume ``/Docs/a.txt`` is the allowed ``/docs/a.txt`` while nothing outside the root is. Writes go
only under the output folder, which must itself lie inside an allowed root. A refusal names the path as the caller
wrote it, never what it resolves to.

Two purposes, one rule each: a DOCUMENT (what the document tools read: extract, document_outline, get_schema_slice,
check_proposals, answer keys) must lie in an allowed root (or the output folder's documents folder); a DATA file
(a bundle, pipeline or document type, read only by the tools meant for them) may also lie in a data folder: the
shipped example data installed with kgspin-blueprint, and the --bundle-dir and --flow-dir folders. A file in a data
folder is never read as a document. The user's key (the state folder) must lie outside every allowed root.

A file that passes the check is read by :meth:`PathPolicy.read` and nothing else: it opens the file once
(:func:`kgspin_mcp.fsio.read_file`) and checks the OPEN file again (its real path through the same rule, and the same
device and inode), so a link swapped in after the check is refused; the bytes it returns are what the tools use.
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from kgspin_mcp.fsio import FileRefused, OutputDir, read_file


class PathRefused(ValueError):
    """A path outside what the server may touch. The message says which roots are allowed."""


#: tool output folders: never read as source documents
SKIPPED_DIR_NAMES = frozenset({".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", ".tox",
                               ".mypy_cache", ".pytest_cache", ".ruff_cache"})
#: whole words that mark a folder as answer data (matched against the folder name's words, case folded)
ANSWER_DATA_WORDS = ("gold", "holdout", "sealed")
EXCLUDED_NOTE = "such folders are treated as answer data, never read as source documents"
#: the folder of the output folder that IS read as documents (texts the server saved there)
DOCUMENTS_DIR = "documents"


def folder_key(name: str) -> str:
    """A folder name as the folder rules compare it: Unicode NFKC (so full-width ``ＧＯＬＤ`` is ``GOLD``), then
    case folded (so ``Node_Modules`` is ``node_modules``)."""
    return unicodedata.normalize("NFKC", name).casefold()


def excluded_folder(name: str) -> str | None:
    """Why the folder ``name`` is not read as source documents, or None. Hidden folders (a leading dot), tool output
    folders, and folders whose name has the whole word gold, holdout or sealed (the name split on characters other
    than letters and digits). Every comparison is on :func:`folder_key`: "gold-set", "my_holdout", "ＧＯＬＤ" and
    "Node_Modules" are excluded, "Goldfinch" and "marigold" are not."""
    key = folder_key(name)
    if key.startswith("."):
        return "a hidden folder"
    if key in SKIPPED_DIR_NAMES:
        return "a tool output folder"
    words = set(re.split(r"[\W_]+", key))
    hit = next((w for w in ANSWER_DATA_WORDS if w in words), None)
    return f"a folder named with the word {hit!r}" if hit else None


def is_skipped_dir(name: str) -> bool:
    return excluded_folder(name) is not None


def resolve(path: str | os.PathLike[str], base: Path | None = None) -> Path:
    """``path`` made absolute (relative paths are read against ``base``), ``~`` expanded, symlinks resolved."""
    p = Path(os.path.expanduser(str(path)))
    if not p.is_absolute():
        p = (base or Path.cwd()) / p
    return p.resolve()


def _identity(p: Path) -> tuple[int, int] | None:
    try:
        st = os.stat(p)
    except (OSError, ValueError):
        return None
    return st.st_dev, st.st_ino


def _same(a: Path, b: Path) -> bool:
    """``a`` and ``b`` (both resolved) name the same folder: equal, or the same file on disk (a different spelling
    on a case-insensitive volume)."""
    if a == b:
        return True
    ia = _identity(a)
    return ia is not None and ia == _identity(b)


def _root_of(p: Path, roots: list[Path]) -> tuple[Path, tuple[str, ...]] | None:
    """The most specific root that holds the resolved path ``p``, and ``p``'s parts below it; None when no root
    does. Each ancestor of ``p`` is compared with each root by :func:`_same`, deepest ancestor first."""
    for anc in (p, *p.parents):
        for r in roots:
            if _same(anc, r):
                return r, p.relative_to(anc).parts
    return None


def _inside(p: Path, root: Path) -> bool:
    return _root_of(p, [root]) is not None


def shown(path: object, limit: int = 200) -> str:
    """The path as the caller wrote it, for a message (quoted, cut at ``limit`` characters)."""
    s = str(path)
    return repr(s if len(s) <= limit else s[:limit] + "...")


@dataclass
class PathPolicy:
    """The allowed roots, the output folder and the read-only shipped data folders."""

    allowed_roots: list[Path]
    output_dir: Path
    #: data folders (shipped example data, --bundle-dir, --flow-dir): read as bundles, pipelines and document
    #: types only, never as documents
    readonly_roots: list[Path] = field(default_factory=list)
    #: read source files that have more than one hard link (off: such a file can be the same file as one outside
    #: the allowed folders)
    allow_hard_links: bool = False
    #: the folder of the user's key (default: :func:`kgspin_mcp.fsio.default_state_dir`); outside every allowed root
    state_dir: Path | None = None

    def __post_init__(self) -> None:
        from kgspin_mcp.fsio import default_state_dir
        self.allowed_roots = [resolve(r) for r in self.allowed_roots]
        self.readonly_roots = [resolve(r) for r in self.readonly_roots]
        self.output_dir = resolve(self.output_dir, self.base)
        if not any(_inside(self.output_dir, r) for r in self.allowed_roots):
            raise PathRefused(f"the output folder {self.output_dir} is not inside an allowed root "
                              f"({self._roots_text()})")
        self.state_dir = resolve(self.state_dir or default_state_dir())
        inside = [r for r in self.allowed_roots if _inside(self.state_dir, r) or _inside(r, self.state_dir)]
        if inside:
            raise PathRefused(f"the key folder {self.state_dir} is inside (or holds) the allowed folder {inside[0]}; "
                              "the key must live outside every allowed folder: pass --state-dir <a folder outside "
                              "them> (or set XDG_STATE_HOME)")
        #: THE writer for everything the server writes (and reads back)
        self.out = OutputDir(self.output_dir, self.state_dir)

    @property
    def base(self) -> Path:
        """Relative tool paths are read against the first allowed root."""
        return self.allowed_roots[0]

    @property
    def documents_dir(self) -> Path:
        return self.output_dir / DOCUMENTS_DIR

    def _roots_text(self) -> str:
        return ", ".join(str(r) for r in self.allowed_roots)

    def source(self, path: str | os.PathLike[str], as_given: object = None, data: bool = False) -> Path:
        """THE check for every path a tool reads (documents, answer keys, bundles, folders, glob prefixes, and every
        path found in a run record): the resolved path, when it lies in an allowed root (or, for a ``data`` file: a
        bundle, pipeline or document type, also in a data folder), no folder between the most specific such root
        and the path itself is one :func:`excluded_folder` names, and it is not in the server's output folder (its
        documents folder excepted); otherwise :class:`PathRefused`, whose message quotes ``as_given`` (default:
        ``path``) and never a resolved path. A file in a data folder is never a document: the most specific root
        that holds a path decides, so a data folder inside an allowed root is a data folder."""
        said = shown(path if as_given is None else as_given)
        try:
            p = resolve(path, self.base)
            hit = _root_of(p, [self.documents_dir] + self.allowed_roots + self.readonly_roots)
            try:
                os.stat(p)
            except FileNotFoundError:
                pass                    # a path that does not exist yet is the caller's to report
        except (OSError, ValueError, RuntimeError):
            raise PathRefused(f"{said}: not a usable path") from None
        if hit is None:
            raise PathRefused(f"{said} is outside the folders this server may read (server_info lists them; the "
                              "operator adds one with --allow <folder>)")
        root, parts = hit
        if not data and root in self.readonly_roots and root not in self.allowed_roots:
            raise PathRefused(f"{said} is in a data folder (shipped example data, --bundle-dir or --flow-dir), whose "
                              "files are read only as bundles, pipelines and document types, never as documents")
        if root != self.documents_dir and _inside(p, self.output_dir):
            raise PathRefused(f"{said} is in the server's own output folder, which is never read as source "
                              f"documents (except its {DOCUMENTS_DIR} folder)")
        for part in parts if p.is_dir() else parts[:-1]:
            why = excluded_folder(part)
            if why:
                raise PathRefused(f"{said}: {part!r} is {why}; {EXCLUDED_NOTE}")
        return p

    def read(self, path: str | os.PathLike[str], cap: int, as_given: object = None,
             data: bool = False) -> tuple[Path, bytes]:
        """THE way a user file is read: :meth:`source` (for the purpose ``data`` says), then
        :func:`kgspin_mcp.fsio.read_file` with this same check applied again to the open file's real path, which
        must also be the checked file (same device and inode). Returns the checked path and at most ``cap`` bytes;
        refuses with :class:`PathRefused`."""
        said = shown(path if as_given is None else as_given)
        p = self.source(path, as_given, data=data)
        want = _identity_nofollow(p)

        def admit(real: Path) -> None:
            try:
                q = self.source(real, data=data)
            except PathRefused:
                raise FileRefused("changed while it was being opened (it now leads outside what the server may "
                                  "read)") from None
            if want is not None and _identity_nofollow(q) != want:
                raise FileRefused("changed while it was being opened")
        try:
            return p, read_file(p, cap=cap, admit=admit, allow_hard_links=self.allow_hard_links)
        except FileRefused as exc:
            raise PathRefused(f"{said}: {exc}") from None

    def describe(self) -> dict:
        return {"allowed_roots": [str(r) for r in self.allowed_roots], "output_dir": str(self.output_dir)}

    def is_inside(self, p: str) -> bool:
        """Whether the text of an absolute path lies in an allowed root or the output folder (no file is
        touched): the rule for which paths a result may show as they are (a data folder's are shown by a label)."""
        q = os.path.normpath(p)
        return any(q == str(r) or q.startswith(str(r).rstrip("/") + "/")
                   for r in [*self.allowed_roots, self.output_dir])


def _identity_nofollow(p: Path) -> tuple[int, int] | None:
    try:
        st = os.lstat(p)
    except OSError:
        return None
    return st.st_dev, st.st_ino
