"""The ONE way the server reads a file and the ONE way it writes one.

Every file the server reads (a user's document, an answer key, a bundle, a run record it wrote earlier) is read by
:func:`read_file`; every file it writes goes through :class:`OutputDir`; the per-user key is created and read by
:func:`load_key`. The test suite runs under a runtime audit hook (``sys.addaudithook``) that fails a test when code
of this package outside this module opens, creates, renames or removes a file; a static scan of the source is a
second line.

**The key and signatures** (:func:`load_key`, :class:`OutputDir`): the output folder is NOT trusted, since anyone who
can put files in an allowed folder (a git clone, an unpacked archive, a sync) can put them there. The server keeps
one random key per user OUTSIDE every allowed folder, in its state folder (``$XDG_STATE_HOME/kgspin-mcp``, else
``~/.local/state/kgspin-mcp``, or ``--state-dir``): the folder is 0700, the key file ``run-key`` 0600, created with
``O_EXCL | O_NOFOLLOW`` and read with ``O_NOFOLLOW``. Every file the server writes and later reads back as its own
(run records, graphs, check records, held proposals, provenance records) is signed with it (an HMAC-SHA256 over the
file's path inside the output folder and its bytes, kept beside it as ``<name>.sig``) and is verified on every read
back: an unsigned or changed file is refused, never used. The output folder itself carries a marker signed with the
key (``.kgspin-mcp-output``); an existing folder without a valid marker is refused unless it is empty.

**Reading** (:func:`read_file`): the path is opened ONCE, with ``O_NOFOLLOW`` (a link at the last component is
refused, never followed) and ``O_NONBLOCK`` (a FIFO cannot block the open). The open descriptor must be a regular
file (``fstat`` on the descriptor) with one link (``st_nlink == 1``: a hard link is refused unless the caller allows
it). The descriptor's real path is then asked of the kernel (``F_GETPATH`` on macOS, ``/proc/self/fd`` on Linux),
the caller's check runs on THAT path (so a folder swapped for a link between the check and the open is caught), and
the path's ``lstat`` must name the same file (device and inode) as the descriptor. At most ``cap + 1`` bytes are
read from the descriptor, so a file that grows after it was checked can never exceed the cap; the bytes are what
the caller uses from then on: nothing re-opens the file by its path.

**Writing** (:class:`OutputDir`): the output folder is opened as a directory with ``O_NOFOLLOW`` on every write; it
must be the folder first seen (same device and inode), owned by the current user and not writable by group or
others. Each folder below it is opened relative to its parent's descriptor with ``O_NOFOLLOW | O_DIRECTORY``, so no
link anywhere in the chain is followed. The file is written to a new temporary file created with
``O_EXCL | O_NOFOLLOW`` in the destination folder, flushed to disk (``fsync``), then renamed over the destination
(an atomic rename, relative to the folder's descriptor). An existing link at the destination is refused, never
followed or replaced.
"""

from __future__ import annotations

import errno
import hashlib
import hmac
import os
import secrets
import shutil
import stat
from collections.abc import Callable
from importlib import resources
from pathlib import Path

try:
    import fcntl
except ImportError:          # pragma: no cover - not on the supported platforms (macOS, Linux)
    fcntl = None  # type: ignore[assignment]

_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | _CLOEXEC
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | _CLOEXEC
_NEW_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | _CLOEXEC
CHUNK = 1 << 20


class FileRefused(ValueError):
    """A file the server will not read or write. The message says why, never which path it resolved to."""


#: the key file in the state folder, the output folder's marker, and the suffix of a signature file
KEY_FILE = "run-key"
MARKER = ".kgspin-mcp-output"
SIG_SUFFIX = ".sig"
_MARKER_HEAD = b"kgspin-mcp output folder (made by the server; its signature is checked with your key)\n"


def default_state_dir() -> Path:
    """Where the per-user key lives by default: ``$XDG_STATE_HOME/kgspin-mcp``, else ``~/.local/state/kgspin-mcp``."""
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(os.path.expanduser("~"), ".local", "state")
    return Path(base) / "kgspin-mcp"


def _private(st: os.stat_result, what: str, fix: str) -> None:
    if st.st_uid != os.geteuid():
        raise FileRefused(f"{what} is not owned by the user running the server; {fix}")
    if st.st_mode & 0o077:
        raise FileRefused(f"{what} is readable or writable by group or others (mode {stat.S_IMODE(st.st_mode):o}); "
                          f"{fix}")


def load_key(state_dir: Path) -> bytes:
    """The user's key (32 random bytes): ``<state_dir>/run-key``, created once. The state folder is created 0700
    when missing and must be a real folder (not a link) owned by the user and private to them (no group or other
    bits); the key file is created with ``O_EXCL | O_NOFOLLOW`` (mode 0600) relative to the folder's descriptor,
    and read with ``O_NOFOLLOW``: it must be a regular file with one link, owned by the user, mode 0600 or
    stricter, holding 64 hex digits. Anything else is refused (:class:`FileRefused`)."""
    state_dir = Path(state_dir)
    fix = f"run `chmod 700 {state_dir}` and `chmod 600 {state_dir / KEY_FILE}`, or pass --state-dir <a new folder>"
    if not os.path.lexists(state_dir):
        os.makedirs(state_dir.parent, exist_ok=True)
        try:
            os.mkdir(state_dir, 0o700)
        except FileExistsError:
            pass
    try:
        dfd = os.open(state_dir, _DIR_FLAGS)
    except OSError as exc:
        raise FileRefused(f"the key folder {state_dir} {_why_open_failed(exc)}") from None
    try:
        _private(os.fstat(dfd), f"the key folder {state_dir}", fix)
        try:
            kfd = os.open(KEY_FILE, _NEW_FLAGS, 0o600, dir_fd=dfd)
        except FileExistsError:
            pass
        else:
            try:
                os.write(kfd, secrets.token_hex(32).encode())
                os.fsync(kfd)
            finally:
                os.close(kfd)
        try:
            kfd = os.open(KEY_FILE, _READ_FLAGS, dir_fd=dfd)
        except OSError as exc:
            raise FileRefused(f"the key file {state_dir / KEY_FILE} {_why_open_failed(exc)}") from None
        try:
            st = os.fstat(kfd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise FileRefused(f"the key file {state_dir / KEY_FILE} is not a plain file of its own; {fix}")
            _private(st, f"the key file {state_dir / KEY_FILE}", fix)
            raw = os.read(kfd, 1024).decode("ascii", "replace").strip()
        finally:
            os.close(kfd)
    finally:
        os.close(dfd)
    if len(raw) != 64 or any(c not in "0123456789abcdef" for c in raw):
        raise FileRefused(f"the key file {state_dir / KEY_FILE} does not hold a key this server wrote; {fix}")
    return bytes.fromhex(raw)


def derive(key: bytes, purpose: str) -> bytes:
    """A key for one purpose (run ids, file signatures, the output folder's marker), derived from the user's key."""
    return hmac.new(key, f"kgspin-mcp/{purpose}".encode(), hashlib.sha256).digest()


def package_text(*parts: str) -> str:
    """A data file shipped inside this package (read-only, installed with it; not a user file)."""
    return (resources.files("kgspin_mcp").joinpath(*parts)).read_text(encoding="utf-8")


def fd_path(fd: int) -> Path:
    """The path the kernel holds for an open descriptor."""
    if fcntl is not None and hasattr(fcntl, "F_GETPATH"):
        buf = fcntl.fcntl(fd, fcntl.F_GETPATH, bytes(1024))
        return Path(os.fsdecode(buf.split(b"\0", 1)[0]))
    proc = f"/proc/self/fd/{fd}"
    if os.path.isdir("/proc/self/fd"):
        return Path(os.readlink(proc))
    raise FileRefused("this platform cannot tell which file an open descriptor is, so nothing is read")


def _why_open_failed(exc: OSError) -> str:
    if exc.errno in (errno.ELOOP, errno.EMLINK):
        return "is a link (links are resolved by the path check first; one that appears after it is refused)"
    if exc.errno == errno.ENOENT:
        return "not found"
    if exc.errno == errno.EISDIR:
        return "is a folder, not a file"
    if exc.errno in (errno.EACCES, errno.EPERM):
        return "not readable (permission denied)"
    return f"cannot be opened ({os.strerror(exc.errno or 0)})"


def read_file(path: Path, *, cap: int, admit: Callable[[Path], object], allow_hard_links: bool = False,
              offset: int = 0, truncate: bool = False) -> bytes:
    """THE reader (module docstring). ``admit`` is called with the open descriptor's real path and raises to refuse
    it. Returns at most ``cap`` bytes from ``offset``; more is refused (:class:`FileRefused` saying the size), or cut
    at ``cap`` when ``truncate`` (a log read in pieces)."""
    try:
        fd = os.open(path, _READ_FLAGS)
    except OSError as exc:
        raise FileRefused(_why_open_failed(exc)) from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise FileRefused("not a regular file")
        if st.st_nlink > 1 and not allow_hard_links:
            raise FileRefused(f"has {st.st_nlink} hard links; a hard-linked file can be the same file as one "
                              "outside the allowed folders, so it is refused (copy it instead)")
        real = fd_path(fd)
        admit(real)
        try:
            lst = os.lstat(real)
        except OSError:
            raise FileRefused("changed while it was being opened") from None
        if (lst.st_dev, lst.st_ino) != (st.st_dev, st.st_ino):
            raise FileRefused("changed while it was being opened")
        if offset:
            os.lseek(fd, offset, os.SEEK_SET)
        chunks, n = [], 0
        while n <= cap:
            b = os.read(fd, min(CHUNK, cap + 1 - n))
            if not b:
                break
            chunks.append(b)
            n += len(b)
        data = b"".join(chunks)
        if n > cap:
            if not truncate:
                size = max(st.st_size - offset, n)
                raise FileRefused(f"{size} bytes is over the per-file cap of {cap} bytes"
                                  + (" (it grew while it was read)" if n > st.st_size - offset else ""))
            data = data[:cap]
        return data
    finally:
        os.close(fd)


def _same_place(a: Path, b: Path) -> bool:
    """Two canonical paths of one folder (equal, or equal ignoring case on a case-insensitive volume)."""
    return a == b or str(a).casefold() == str(b).casefold()


class OutputDir:
    """The output folder, and THE writer: every file the server writes is written by :meth:`write` (or, for a log
    the engine appends to, opened by :meth:`open_append`), every file it wrote is read back by :meth:`read`."""

    def __init__(self, root: Path, state_dir: Path | None = None) -> None:
        self.root = Path(root)
        #: where the user's key lives (default :func:`default_state_dir`, read when the key is first needed)
        self.state_dir = Path(state_dir) if state_dir else None
        self._ident: tuple[int, int] | None = None
        self._key: bytes | None = None

    # ------------------------------------------------------------------------------------------ the key
    def key(self) -> bytes:
        """The user's key (:func:`load_key`), loaded once."""
        if self._key is None:
            if self.state_dir is None:
                self.state_dir = default_state_dir()
            self._key = load_key(self.state_dir)
        return self._key

    def mac(self, path: Path, data: bytes) -> str:
        """The signature of ``data`` written at ``path``: HMAC-SHA256 under the signing key over the path inside the
        output folder and the bytes (so a signed file moved to another place does not verify)."""
        rel = "/".join(self.parts(path)).encode()
        return hmac.new(derive(self.key(), "file-signature"), rel + b"\0" + data, hashlib.sha256).hexdigest()

    def not_ours(self) -> FileRefused:
        return FileRefused(
            f"the output folder {self.root} was not made by this server for you: it holds files but no marker "
            f"signed with your key (kept outside the allowed folders, in {self.state_dir or default_state_dir()}), "
            "so nothing in it is trusted or used. Delete the folder (it is re-made empty), or pass --output-dir "
            "<a new folder>")

    def _adopt(self, fd: int) -> None:
        """The output folder's marker: verified when present; written (exclusively) when the folder is empty; an
        existing folder that holds anything but no valid marker is refused."""
        want = _MARKER_HEAD + hmac.new(derive(self.key(), "output-folder"), b"marker",
                                       hashlib.sha256).hexdigest().encode() + b"\n"
        try:
            mfd = os.open(MARKER, _READ_FLAGS, dir_fd=fd)
        except FileNotFoundError:
            if os.listdir(fd):
                raise self.not_ours() from None
            try:
                mfd = os.open(MARKER, _NEW_FLAGS, 0o600, dir_fd=fd)
            except FileExistsError:
                raise self.not_ours() from None
            try:
                os.write(mfd, want)
                os.fsync(mfd)
            finally:
                os.close(mfd)
            return
        except OSError:
            raise self.not_ours() from None
        try:
            st = os.fstat(mfd)
            got = os.read(mfd, 4096) if stat.S_ISREG(st.st_mode) and st.st_nlink == 1 else b""
        finally:
            os.close(mfd)
        if not hmac.compare_digest(got, want):
            raise self.not_ours()

    # ------------------------------------------------------------------------------------------ the chain
    def _open_root(self) -> int:
        if self._ident is None and not os.path.lexists(self.root):
            prepare_output_dir(self.root)          # first use: created 0700, as the server creates it at start
        try:
            fd = os.open(self.root, _DIR_FLAGS)
        except OSError as exc:
            raise FileRefused(f"the output folder {_why_open_failed(exc)}") from None
        try:
            st = os.fstat(fd)
            if st.st_uid != os.geteuid():
                raise FileRefused("the output folder is not owned by the user running the server; refusing to "
                                  "write there (choose another --output-dir)")
            if st.st_mode & 0o022:
                raise FileRefused("the output folder is writable by group or others; refusing to write there (run "
                                  "`chmod go-w` on it, or choose another --output-dir)")
            ident = (st.st_dev, st.st_ino)
            if self._ident is None:
                if not _same_place(fd_path(fd), self.root):
                    raise FileRefused("the output folder is not where it was configured (a link in its path?)")
                self._adopt(fd)
                self._ident = ident
            elif ident != self._ident:
                raise FileRefused("the output folder was replaced while the server ran; refusing to write")
            return fd
        except BaseException:
            os.close(fd)
            raise

    def ready(self) -> None:
        """Open the output folder once (creating it, or checking its marker): refuses a folder this server did not
        make for the user (:meth:`not_ours`). The server calls it at start, so it refuses to start rather than
        fail at the first tool call."""
        os.close(self._open_root())

    def parts(self, path: Path) -> tuple[str, ...]:
        """``path``'s parts below the output folder; refused when it is not below it (judged by the text of the
        path: nothing is resolved)."""
        try:
            rel = Path(path).relative_to(self.root)
        except ValueError:
            raise FileRefused("outside the output folder; the server writes nowhere else") from None
        if any(p in ("", ".", "..") for p in rel.parts):
            raise FileRefused("not a plain path inside the output folder")
        return rel.parts

    def _dir_fd(self, parts: tuple[str, ...], create: bool) -> int:
        fd = self._open_root()
        try:
            for name in parts:
                if create:
                    try:
                        os.mkdir(name, 0o700, dir_fd=fd)
                    except FileExistsError:
                        pass
                try:
                    nfd = os.open(name, _DIR_FLAGS, dir_fd=fd)
                except OSError as exc:
                    raise FileRefused(f"a folder in the output path {_why_open_failed(exc)}") from None
                os.close(fd)
                fd = nfd
            return fd
        except BaseException:
            os.close(fd)
            raise

    # ------------------------------------------------------------------------------------------ writing
    def write(self, path: Path, data: bytes, mode: int = 0o600) -> Path:
        """THE writer (module docstring). Returns ``path``."""
        *folders, name = self.parts(path)
        fd = self._dir_fd(tuple(folders), create=True)
        try:
            try:
                st = os.lstat(name, dir_fd=fd)
            except FileNotFoundError:
                st = None
            if st is not None and not stat.S_ISREG(st.st_mode):
                raise FileRefused(f"{name}: something other than a regular file (a link?) is already there; it is "
                                  "never written through or replaced")
            tmp = f".{name}.{secrets.token_hex(8)}.tmp"
            tfd = os.open(tmp, _NEW_FLAGS, mode, dir_fd=fd)
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(tfd, view):]
                os.fsync(tfd)
            except BaseException:
                os.close(tfd)
                os.unlink(tmp, dir_fd=fd)
                raise
            os.close(tfd)
            try:
                os.rename(tmp, name, src_dir_fd=fd, dst_dir_fd=fd)
            except BaseException:
                os.unlink(tmp, dir_fd=fd)
                raise
            return Path(path)
        finally:
            os.close(fd)

    def write_signed(self, path: Path, data: bytes) -> Path:
        """:meth:`write` ``data`` and its signature (:meth:`mac`, in ``<name>.sig``): a file the server will read
        back as its own. Returns ``path``."""
        sig = self.mac(path, data).encode()
        self.write(path, data)
        self.write(_sig_path(path), sig)
        return Path(path)

    def create_new(self, path: Path, data: bytes) -> bool:
        """Write ``path`` only if nothing is there (created exclusively, never replacing anything). False when
        something already was."""
        *folders, name = self.parts(path)
        fd = self._dir_fd(tuple(folders), create=True)
        try:
            try:
                tfd = os.open(name, _NEW_FLAGS, 0o600, dir_fd=fd)
            except FileExistsError:
                return False
            try:
                view = memoryview(data)
                while view:
                    view = view[os.write(tfd, view):]
                os.fsync(tfd)
            finally:
                os.close(tfd)
            return True
        finally:
            os.close(fd)

    def open_append(self, path: Path) -> int:
        """A descriptor to append to ``path`` (a log handed to a child process): opened without following a link,
        and it must be a regular file with one link. The caller closes it."""
        *folders, name = self.parts(path)
        fd = self._dir_fd(tuple(folders), create=True)
        try:
            lfd = os.open(name, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | _CLOEXEC, 0o600, dir_fd=fd)
        except OSError as exc:
            raise FileRefused(f"{name} {_why_open_failed(exc)}") from None
        finally:
            os.close(fd)
        st = os.fstat(lfd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
            os.close(lfd)
            raise FileRefused(f"{name}: not a regular file of this server's; refusing to append to it")
        return lfd

    def mkdirs(self, path: Path) -> Path:
        """Create ``path`` (and the folders above it) as real folders, mode 0700."""
        os.close(self._dir_fd(self.parts(path), create=True))
        return Path(path)

    def new_dir(self, path: Path) -> bool:
        """Create the folder ``path``; True when this call created it, False when a real folder was already there
        (anything else there is refused)."""
        *folders, name = self.parts(path)
        fd = self._dir_fd(tuple(folders), create=True)
        try:
            try:
                os.mkdir(name, 0o700, dir_fd=fd)
                return True
            except FileExistsError:
                os.close(os.open(name, _DIR_FLAGS, dir_fd=fd))      # refuses a link or a file
                return False
        except OSError as exc:
            raise FileRefused(f"{name} {_why_open_failed(exc)}") from None
        finally:
            os.close(fd)

    def remove_file(self, path: Path) -> None:
        """Remove the file (or link) ``path``; nothing there is fine. A link is removed, never followed."""
        *folders, name = self.parts(path)
        try:
            fd = self._dir_fd(tuple(folders), create=False)
        except FileRefused:
            return
        try:
            for n in (name, name + SIG_SUFFIX):
                try:
                    os.unlink(n, dir_fd=fd)
                except FileNotFoundError:
                    pass
        finally:
            os.close(fd)

    def remove_tree(self, path: Path) -> None:
        """Remove the folder ``path`` and all in it, without following any link (``shutil.rmtree`` on the parent's
        descriptor)."""
        *folders, name = self.parts(path)
        try:
            fd = self._dir_fd(tuple(folders), create=False)
        except FileRefused:
            return
        try:
            try:
                st = os.lstat(name, dir_fd=fd)
            except FileNotFoundError:
                return
            if stat.S_ISDIR(st.st_mode):
                shutil.rmtree(name, dir_fd=fd)
            else:
                os.unlink(name, dir_fd=fd)
        finally:
            os.close(fd)

    # ------------------------------------------------------------------------------------------ reading back
    def admit(self, real: Path) -> None:
        """A file the server reads back must lie in the output folder: one of the real path's folders is the output
        folder itself (same device and inode)."""
        fd = self._open_root()
        try:
            ident = (os.fstat(fd).st_dev, os.fstat(fd).st_ino)
        finally:
            os.close(fd)
        for anc in Path(real).parents:
            try:
                st = os.lstat(anc)
            except OSError:
                continue
            if (st.st_dev, st.st_ino) == ident:
                return
        raise FileRefused("not inside the output folder")

    def read(self, path: Path, cap: int, offset: int = 0, truncate: bool = False) -> bytes:
        """A file the server wrote, read back with :func:`read_file`. It is data to check, never trusted as it is."""
        self.parts(path)
        return read_file(Path(path), cap=cap, admit=self.admit, offset=offset, truncate=truncate)

    def read_signed(self, path: Path, cap: int) -> bytes:
        """A file the server wrote with :meth:`write_signed`, read back with :func:`read_file`; refused
        (:class:`FileRefused`) unless its signature verifies under the user's key."""
        data = self.read(path, cap)
        try:
            sig = self.read(_sig_path(path), 256).strip()
        except FileRefused:
            sig = b""
        if not hmac.compare_digest(sig, self.mac(path, data).encode()):
            raise FileRefused(f"{Path(path).name} is not signed with your key (this server did not write it, or it "
                              "was changed since), so it is not used")
        return data

    def is_file(self, path: Path) -> bool:
        """Whether a regular file (not a link) is at ``path``."""
        try:
            return stat.S_ISREG(os.lstat(path).st_mode) and bool(self.parts(path))
        except (OSError, FileRefused):
            return False

    def entries(self, path: Path) -> list[tuple[str, str, float]]:
        """``(name, kind, modification time)`` of each entry of the folder ``path``, listed through its descriptor;
        kind is ``dir``, ``file``, ``link`` or ``other`` (a link is never followed)."""
        try:
            fd = self._dir_fd(self.parts(path) if Path(path) != self.root else (), create=False)
        except FileRefused:
            return []
        try:
            out = []
            with os.scandir(fd) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    kind = ("link" if stat.S_ISLNK(st.st_mode) else "dir" if stat.S_ISDIR(st.st_mode)
                            else "file" if stat.S_ISREG(st.st_mode) else "other")
                    out.append((e.name, kind, st.st_mtime))
            return sorted(out)
        finally:
            os.close(fd)

    def links_below(self, path: Path) -> list[str]:
        """The names of links (and other non-regular entries) anywhere below the folder ``path``: a run folder
        must hold none before the engine writes into it."""
        found = []
        for name, kind, _ in self.entries(path):
            if kind == "dir":
                found += [f"{name}/{n}" for n in self.links_below(Path(path) / name)]
            elif kind != "file":
                found.append(name)
        return found


def _sig_path(path: Path) -> Path:
    return Path(path).with_name(Path(path).name + SIG_SUFFIX)


def prepare_output_dir(path: Path) -> None:
    """Create the output folder (mode 0700) when it is missing; when it exists it must be a real folder owned by the
    current user and not writable by group or others, else :class:`FileRefused` (the server does not start)."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        os.makedirs(path.parent, exist_ok=True)
        os.mkdir(path, 0o700)
        os.chmod(path, 0o700)
        return
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
        raise FileRefused(f"the output folder {path} exists and is not a real folder (a link or a file)")
    if st.st_uid != os.geteuid():
        raise FileRefused(f"the output folder {path} exists and is not owned by you; choose another --output-dir")
    if st.st_mode & 0o022:
        raise FileRefused(f"the output folder {path} is writable by group or others; run `chmod go-w` on it or "
                          "choose another --output-dir")
