"""Local conversion of a fetched document (HTML, optionally PDF) into the plain text the engine reads.

HTML follows one rule, :data:`HTML_RULE`, its element lists held in ``data/html_text.json``. The same bytes always
give the same text: the conversion reads nothing but the bytes and the data file.

PDF is converted only when the optional PDF library is installed (``pip install "kgspin-mcp[pdf]"``); it is
imported lazily, at the first PDF. The server never fetches anything: these functions read local bytes only.
"""

from __future__ import annotations

import contextlib
import html.parser
import importlib.metadata
import io
import json
import re
import signal
import threading
import time

from kgspin_mcp import __version__
from kgspin_mcp.fsio import package_text

_RULES = json.loads(package_text("data", "html_text.json"))
DROP = frozenset(_RULES["drop_elements"])
VOID = frozenset(_RULES["void_elements"])
BLOCK = frozenset(_RULES["block_elements"])
ROW = frozenset(_RULES["row_elements"])
CELL = frozenset(_RULES["cell_elements"])
CELL_SEP = _RULES["cell_separator"]
HIDDEN_ATTR = _RULES["hidden_attribute"]
HIDDEN_STYLE = _RULES["hidden_style"]

HTML_RULE = ("the text of every element is kept, in document order, except inside a dropped element (head, script, "
             "style, ix:header, ...: data/html_text.json lists them) or an element marked hidden (the hidden "
             "attribute, or display:none in its style); a block element (p, div, h1-h6, li, br, ...) starts a new "
             "paragraph; a table row becomes one paragraph of its non-empty cells joined by ' | '; character "
             "references are decoded and runs of whitespace inside a paragraph collapse to one space; every other "
             "element (inline-XBRL ix: tags, span, a, b, font, ...) is transparent; paragraphs are separated by a "
             "blank line; the text is read as UTF-8, else in the charset the file declares, else as Latin-1")
HTML_SUFFIXES = (".html", ".htm", ".xhtml")
PDF_SUFFIXES = (".pdf",)
#: most pages of one PDF the server converts (its raw bytes are capped by --max-file-bytes before it is read)
MAX_PDF_PAGES = 2000
#: most seconds the conversion of one PDF may take; the text it gives is also capped (at --max-file-bytes characters,
#: the cap on the saved text): a PDF whose pages share one content stream, or that decompresses to far more than its
#: size, is stopped by these, not by the page count
MAX_PDF_SECONDS = 60.0
#: bumped whenever the HTML rule or its data file changes what text a given file gives
HTML_CONVERTER_VERSION = "1"
PDF_EXTRA = 'pip install "kgspin-mcp[pdf]"'
CONVERTED_NOTE = ("converted locally to plain text; evidence offsets and sentences refer to the converted text, "
                  "not to the original file")


class ConversionRefused(ValueError):
    """The file cannot be converted here (no PDF library, unreadable bytes, no text)."""


def _hidden(attrs: list[tuple[str, str | None]]) -> bool:
    for k, v in attrs:
        if k == HIDDEN_ATTR:
            return True
        if k == "style" and v and HIDDEN_STYLE in re.sub(r"\s+", "", v.lower()):
            return True
    return False


class _Text(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.paragraphs: list[str] = []
        self.buf: list[str] = []
        self.rows: list[list[str] | None] = []     # one entry per open table: the cells of its current row
        self.skip: list[str] = []                  # the dropped element we are inside, and same-name nesting
        self.skip_depth = 0

    # ------------------------------------------------------------------ paragraphs and rows
    def _flush(self) -> None:
        s = " ".join("".join(self.buf).split())
        self.buf = []
        if not s:
            return
        if self.rows and self.rows[-1] is not None:
            self.rows[-1].append(s)              # text inside a row outside any cell still belongs to the row
        else:
            self.paragraphs.append(s)

    def _end_row(self) -> None:
        self._flush()
        if self.rows and self.rows[-1] is not None:
            cells, self.rows[-1] = self.rows[-1], None
            if cells:
                self.paragraphs.append(CELL_SEP.join(cells))

    # ------------------------------------------------------------------ parser callbacks
    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if self.skip:
            if tag == self.skip[0] and tag not in VOID:
                self.skip_depth += 1
            return
        if tag not in VOID and (tag in DROP or _hidden(attrs)):
            self.skip, self.skip_depth = [tag], 0
            return
        if tag == "table":
            self._flush()
            self.rows.append(None)
        elif tag in ROW:
            self._end_row()
            if self.rows:
                self.rows[-1] = []
        elif tag in CELL:
            self._flush()
        elif tag in BLOCK:
            self._flush()

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if not self.skip and (tag in BLOCK or tag in CELL or tag in ROW):
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if self.skip:
            if tag == self.skip[0]:
                if self.skip_depth:
                    self.skip_depth -= 1
                else:
                    self.skip = []
            return
        if tag == "table":
            self._end_row()
            if self.rows:
                self.rows.pop()
            self._flush()
        elif tag in ROW:
            self._end_row()
        elif tag in CELL or tag in BLOCK:
            self._flush()

    def handle_data(self, data: str) -> None:
        if not self.skip:
            self.buf.append(data)

    def text(self) -> str:
        while self.rows:
            self._end_row()
            self.rows.pop()
        self._flush()
        return "\n\n".join(self.paragraphs) + ("\n" if self.paragraphs else "")


def _decode(data: bytes) -> str:
    """HTML bytes as text: UTF-8 (a byte-order mark is dropped), else the charset the document declares in its first
    bytes, else Latin-1 (which decodes any bytes; the declared-charset look is one regex, no guessing)."""
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    m = re.search(rb"""charset\s*=\s*["']?([A-Za-z0-9._-]+)""", data[:4096])
    if m:
        try:
            return data.decode(m.group(1).decode("ascii"))
        except (LookupError, UnicodeDecodeError):
            pass
    return data.decode("latin-1")


def html_to_text(data: bytes) -> str:
    """The plain text of an HTML file (the module docstring's rule). Deterministic: same bytes, same text."""
    p = _Text()
    p.feed(_decode(data))
    p.close()
    return p.text()


def pdf_library() -> tuple[str, str] | None:
    """(name, version) of the optional PDF library when it is importable, else None. Nothing is installed."""
    try:
        import pypdf  # noqa: F401 - only checking that it imports
    except ImportError:
        return None
    try:
        return "pypdf", importlib.metadata.version("pypdf")
    except importlib.metadata.PackageNotFoundError:
        return "pypdf", "unknown"


class _PdfTimeout(BaseException):
    """The PDF timer's interrupt. A BaseException, so a library's own ``except Exception`` cannot swallow it."""


@contextlib.contextmanager
def _deadline(seconds: float):
    """Interrupt the enclosed code after ``seconds`` (a SIGALRM timer, on the main thread, where the server runs its
    tools). Off the main thread no timer can interrupt it and only the checks between pages apply."""
    if threading.current_thread() is not threading.main_thread() or not hasattr(signal, "setitimer"):
        yield
        return

    def ring(_sig, _frame):
        raise _PdfTimeout()
    old = signal.signal(signal.SIGALRM, ring)
    signal.setitimer(signal.ITIMER_REAL, max(0.001, seconds))
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


def pdf_to_text(data: bytes, max_chars: int = 5_000_000, max_seconds: float | None = None) -> str:
    """The text layer of a PDF, page by page (pages separated by a blank line), through the optional PDF library.
    A scanned PDF with no text layer gives no text and is refused: this server does no OCR. A PDF of more than
    :data:`MAX_PDF_PAGES` pages is refused before any page is read. The WORK is bounded too: the conversion stops,
    refused, once its text passes ``max_chars`` characters or it has run ``max_seconds`` (default
    :data:`MAX_PDF_SECONDS`), checked after every page and, on the main thread, by a timer that interrupts a page
    that never ends (its interrupt derives from BaseException, so a library's ``except Exception`` does not swallow
    it; code that catches BaseException, or a page stuck in C code that does not return to Python, is not
    interrupted: only the check after the page then applies). Synchronous: the server waits while it runs."""
    seconds = MAX_PDF_SECONDS if max_seconds is None else max_seconds
    if pdf_library() is None:
        raise ConversionRefused(f"PDF is read only with the optional PDF extra installed ({PDF_EXTRA}); "
                                "otherwise save the filing as HTML or text, or pass its text with add_document")
    import pypdf
    slow = ConversionRefused(f"converting the PDF took longer than {seconds:g} s, the cap per file; save the part "
                             "you need as text")
    t0 = time.monotonic()
    pages: list[str] = []
    chars = 0
    try:
        with _deadline(seconds):
            try:
                reader = pypdf.PdfReader(io.BytesIO(data))
                n = len(reader.pages)
            except _PdfTimeout:
                raise
            except Exception as exc:  # noqa: BLE001 - any library failure is one refusal
                raise ConversionRefused(f"the PDF library could not read this file: {exc}") from None
            if n > MAX_PDF_PAGES:
                raise ConversionRefused(f"the PDF has {n} pages, over the cap of {MAX_PDF_PAGES} pages; split it, "
                                        "or save the part you need as text")
            for page in reader.pages:
                try:
                    text = " ".join((page.extract_text() or "").split())
                except _PdfTimeout:
                    raise
                except Exception as exc:  # noqa: BLE001 - any library failure is one refusal
                    raise ConversionRefused(f"the PDF library could not read this file: {exc}") from None
                chars += len(text) + 2
                if chars > max_chars:
                    raise ConversionRefused(f"the PDF's text passes {max_chars} characters, the cap on a document's "
                                            "text (--max-file-bytes); split it, or save the part you need as text")
                if time.monotonic() - t0 > seconds:
                    raise slow
                pages.append(text)
    except _PdfTimeout:
        raise slow from None
    return "\n\n".join(p for p in pages if p) + "\n"


def converter(suffix: str) -> dict:
    """The name and version recorded with a conversion of a file with ``suffix``."""
    if suffix in PDF_SUFFIXES:
        lib = pdf_library()
        name, ver = lib if lib else ("pypdf", "not installed")
        return {"name": f"kgspin-mcp pdf text via {name}", "version": f"{__version__}/{ver}"}
    return {"name": "kgspin-mcp html text (Python html.parser)",
            "version": f"{__version__}/{HTML_CONVERTER_VERSION}"}


def convert(suffix: str, data: bytes, max_chars: int = 5_000_000) -> str:
    """The plain text of a file with ``suffix`` (one of :data:`HTML_SUFFIXES` or :data:`PDF_SUFFIXES`); a PDF's
    work is bounded by ``max_chars`` and :data:`MAX_PDF_SECONDS`."""
    text = pdf_to_text(data, max_chars) if suffix in PDF_SUFFIXES else html_to_text(data)
    if not text.strip():
        raise ConversionRefused("the file has no text once converted (for a PDF: perhaps a scan with no text layer)")
    return text
