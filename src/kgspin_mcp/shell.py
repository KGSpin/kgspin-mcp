"""The report shell: one static HTML page (CSS and script inline, no run data, nothing loaded from anywhere) that
draws a view from its data block.

Two wrappers, one renderer:

* the standalone file (``page``): the shell with the data block embedded in
  ``<script type="application/json" id="kgspin-data">``; it draws itself when opened, offline;
* the MCP App (``app_html``, served as ``ui://kgspin/report`` with the MCP Apps mime type): the same shell with no
  data. In a host that supports MCP Apps it runs in a sandboxed frame and receives the data block from the
  ``render_view`` tool result over the host bridge (postMessage, JSON-RPC 2.0): it sends ``ui/initialize`` and
  ``ui/notifications/initialized``, reads ``ui/notifications/tool-result`` (the view is in ``structuredContent``),
  follows ``ui/notifications/host-context-changed`` (theme and style variables), answers ``ui/resource-teardown``,
  and reports its size with ``ui/notifications/size-changed``. It makes no other call.

All text from the data is written with ``textContent``, never parsed as HTML.
"""

from __future__ import annotations

import html

from kgspin_mcp import __version__
from kgspin_mcp.fsio import package_text

APP_URI = "ui://kgspin/report"
APP_MIME = "text/html;profile=mcp-app"
APP_PROTOCOL_VERSION = "2026-01-26"
EXTENSION_ID = "io.modelcontextprotocol/ui"
DATA_SLOT = "<!--kgspin-data-->"
FOOTER = ("This page shows extraction results from the local KGSpin engine, filled in by the kgspin-mcp server from "
          "the run files named on it, except text labelled where it is shown: the block marked \"Written by the "
          "assistant\" holds the chat assistant's question, answer and cited ids, and the answer-key section shows "
          "the entries, sentences and reasons of the key file the user wrote. Nodes are grouped by name match, which "
          "is not entity resolution.")

CSS = package_text("report", "report.css")
JS = package_text("report", "report.js")

TEMPLATE = ("<!DOCTYPE html>\n<html lang=\"en\"><head><meta charset=\"utf-8\">"
            "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; "
            "script-src 'unsafe-inline'; img-src data:\">"
            "<title>{title}</title><style>{css}</style></head><body>"
            "<svg id=\"ns\" width=\"0\" height=\"0\" aria-hidden=\"true\" style=\"position:absolute\"></svg>"
            "<main id=\"app\" data-version=\"{version}\" data-protocol=\"{protocol}\"></main>"
            "<footer role=\"contentinfo\">{footer}</footer>"
            + DATA_SLOT + "<script>{js}</script></body></html>\n")


def _shell(title: str) -> str:
    return (TEMPLATE.replace("{title}", html.escape(title)).replace("{css}", CSS).replace("{version}", __version__)
            .replace("{protocol}", APP_PROTOCOL_VERSION).replace("{footer}", html.escape(FOOTER))
            .replace("{js}", JS))


def app_html() -> str:
    """The MCP App resource: the shell with no data."""
    return _shell("KGSpin report").replace(DATA_SLOT, "")


def page(block: str, sha: str) -> str:
    """The standalone file: the shell with ``block`` (already safe inside a script element) embedded."""
    return _shell(f"KGSpin report {sha[:12]}").replace(
        DATA_SLOT, f"<script type=\"application/json\" id=\"kgspin-data\" data-sha256=\"{sha}\">{block}</script>")
