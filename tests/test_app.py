"""The report as an MCP App, over a real (in-memory) MCP client session: the tool declares its view resource, the
resource is served with the MCP Apps mime type and carries no run data, the server advertises the extension, and
the data the app receives equals the data block of the standalone file."""

from __future__ import annotations

import json
import re
from pathlib import Path

import anyio
import pytest
from mcp import types
from mcp.shared.memory import create_connected_server_and_client_session

from kgspin_mcp import shell as UI
from kgspin_mcp import view as V
from kgspin_mcp.server import app_host, build_server

from .test_questions import ACQ, PART, acq_output, make_run, part_output
from .test_view import assert_self_contained, raw_block


@pytest.fixture
def apps_client(monkeypatch):
    """Make the test client declare MCP Apps support, as an Apps host does at initialization."""
    plain = types.ClientCapabilities

    def with_apps(**kw):
        return plain(**kw, extensions={UI.EXTENSION_ID: {"mimeTypes": [UI.APP_MIME]}})
    monkeypatch.setattr(types, "ClientCapabilities", with_apps)


def session_run(mcp, body):
    async def main():
        async with create_connected_server_and_client_session(mcp) as client:
            return await body(client)
    return anyio.run(main)


def test_tool_declares_the_app_and_resource_is_served(state) -> None:
    mcp = build_server(state)

    async def body(client):
        tools = {t.name: t for t in (await client.list_tools()).tools}
        resources = (await client.list_resources()).resources
        read = await client.read_resource(UI.APP_URI)
        return tools, resources, read, client.get_server_capabilities()
    tools, resources, read, caps = session_run(mcp, body)
    meta = tools["render_view"].meta
    assert meta == {"ui": {"resourceUri": UI.APP_URI, "visibility": ["model", "app"]}}   # no deprecated flat key
    assert not any((t.meta or {}).get("ui") for n, t in tools.items() if n != "render_view")
    res = [r for r in resources if str(r.uri) == UI.APP_URI]
    assert len(res) == 1 and res[0].mimeType == UI.APP_MIME
    assert res[0].meta["ui"]["csp"] == {"connectDomains": [], "resourceDomains": []}
    (content,) = read.contents
    assert content.mimeType == UI.APP_MIME and content.text == UI.app_html()
    assert caps.model_extra["extensions"][UI.EXTENSION_ID] == {"mimeTypes": [UI.APP_MIME]}


def test_app_shell_has_no_run_data_and_no_external_references() -> None:
    shell = UI.app_html()
    assert_self_contained(shell)
    assert 'id="kgspin-data"' not in shell and UI.DATA_SLOT not in shell
    assert "ui/initialize" in shell and "ui/notifications/tool-result" in shell
    assert shell == UI.app_html()                        # static: the same bytes every time
    # one renderer: the standalone page is the same shell with the data block added
    page, sha = V.render({"edges": [], "nodes": []})
    without = re.sub(r'<script type="application/json" id="kgspin-data"[^>]*>.*?</script>', "", page, flags=re.S)
    assert without.replace(f"KGSpin report {sha[:12]}", "KGSpin report") == shell


def test_app_receives_the_same_data_as_the_file(state, workdir, apps_client) -> None:
    make_run(state, workdir, "run-a", {"acq": (ACQ, acq_output()), "part": (PART, part_output())})
    mcp = build_server(state)

    async def body(client):
        a = await client.call_tool("render_view", {"question": "who bought whom?"})
        b = await client.call_tool("render_view", {"question": "who bought whom?"})
        info = await client.call_tool("server_info", {})
        return a, b, info
    a, b, info = session_run(mcp, body)
    assert not a.isError and a.structuredContent == b.structuredContent
    sc = a.structuredContent
    page = Path(sc["path"]).read_text(encoding="utf-8")
    assert V.data_block(sc["view"]) == raw_block(page) and V.view_sha256(raw_block(page)) == sc["view_sha256"]
    assert sc["delivery"].startswith("in the conversation") and "do not reproduce it" in a.content[0].text
    assert "html" not in sc and len(a.content) == 1 and a.content[0].type == "text"
    views = json.loads(info.content[0].text)["views"]
    assert views["delivery"]["this_client"].startswith("in the conversation")


def test_host_without_apps_gets_the_file(state, workdir) -> None:
    make_run(state, workdir, "run-a", {"acq": (ACQ, acq_output())})
    mcp = build_server(state)

    async def body(client):
        return await client.call_tool("render_view", {"mermaid": True})
    r = session_run(mcp, body)
    sc = r.structuredContent
    assert sc["delivery"].startswith("as a saved file") and sc["path"] in r.content[0].text
    assert sc["mermaid"].startswith("flowchart")


def test_app_host_reads_the_declared_extension() -> None:
    class Ctx:
        def __init__(self, caps):
            self.request_context = type("R", (), {"session": type("S", (), {
                "client_params": type("P", (), {"capabilities": caps})()})()})()
    yes = types.ClientCapabilities(extensions={UI.EXTENSION_ID: {"mimeTypes": [UI.APP_MIME]}})
    assert app_host(Ctx(yes)) is True
    assert app_host(Ctx(types.ClientCapabilities())) is False
    assert app_host(Ctx(types.ClientCapabilities(extensions={UI.EXTENSION_ID: {"mimeTypes": ["text/html"]}}))) \
        is False
    assert app_host(None) is False
