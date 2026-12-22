"""``kgspin-mcp``: start the server (stdio transport).

    kgspin-mcp --allow ~/reports                 # read ~/reports, write to ~/reports/.kgspin-mcp-out
    kgspin-mcp --allow ~/reports --allow ~/notes --output-dir ~/reports/kgspin-out

``--allow`` is required: with none the server refuses to start. The output folder is created readable by its owner
alone (0700) with a marker signed with the user's key; an existing one must be a real folder (not a link) owned by
the user running the server, not writable by group or others, and carry that marker (or be empty), else the server
refuses to start. The key lives outside every allowed folder, in the state folder (``--state-dir``; default
``$XDG_STATE_HOME/kgspin-mcp``, else ``~/.local/state/kgspin-mcp``).
"""

from __future__ import annotations

import argparse
import logging
import sys

from kgspin_mcp import __version__
from kgspin_mcp.catalog import Catalog, shipped_roots
from kgspin_mcp.documents import Limits
from kgspin_mcp.fsio import FileRefused, prepare_output_dir
from kgspin_mcp.paths import PathPolicy, PathRefused, resolve
from kgspin_mcp.runs import RunStore
from kgspin_mcp.server import ServerState, build_server

NO_ALLOW = "kgspin-mcp: no --allow folder given; start it with --allow <folder> (the folders it may read)"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="kgspin-mcp", description="MCP server for the KGSpin extraction engine "
                                 "(stdio transport).")
    ap.add_argument("--allow", action="append", default=[], metavar="DIR",
                    help="a folder the server may read (repeatable; required: the server reads nothing else)")
    ap.add_argument("--output-dir", default=None, metavar="DIR",
                    help="where graphs are written; must be inside an allowed folder "
                         "(default: <first allowed folder>/.kgspin-mcp-out, hidden). Created 0700 with a marker "
                         "signed with your key; an existing one must be owned by you, not group- or "
                         "world-writable, and carry that marker or be empty (one this server did not make is "
                         "refused: delete it or choose another)")
    ap.add_argument("--state-dir", default=None, metavar="DIR",
                    help="where the server keeps your key (it signs everything the server writes in the output "
                         "folder, so nothing planted there is used); must be outside every allowed folder. Created "
                         "0700, key 0600. Default: $XDG_STATE_HOME/kgspin-mcp, else ~/.local/state/kgspin-mcp")
    ap.add_argument("--bundle-dir", action="append", default=[], metavar="DIR",
                    help="a folder of compiled bundles (*.compiled.json) to offer, read-only (repeatable). Its files "
                         "are read only as bundles, never as documents")
    ap.add_argument("--flow-dir", action="append", default=[], metavar="DIR",
                    help="a folder of extra pipeline files (*.FLOW.yaml), read-only, searched before the shipped "
                         "ones (repeatable). Its files are read only as pipelines, never as documents")
    ap.add_argument("--allow-model-download", action="store_true",
                    help="let extraction runs download missing models (about 3.4 GB on first use). Off by default: "
                         "the server then never touches the network and reports the setup command instead")
    ap.add_argument("--allow-hard-links", action="store_true",
                    help="read documents that have more than one hard link. Off by default: a file with another "
                         "name elsewhere (perhaps outside the allowed folders) is refused, since its content can "
                         "be changed through that name")
    ap.add_argument("--max-files", type=int, default=Limits.max_files, help="most documents per call")
    ap.add_argument("--max-file-bytes", type=int, default=Limits.max_file_bytes, help="largest document, in bytes")
    ap.add_argument("--max-total-bytes", type=int, default=Limits.max_total_bytes,
                    help="most bytes of documents per call")
    ap.add_argument("--version", action="version", version=f"kgspin-mcp {__version__}")
    return ap.parse_args(argv)


def make_state(a: argparse.Namespace) -> ServerState:
    if not a.allow:
        raise SystemExit(NO_ALLOW)
    roots = [resolve(d) for d in a.allow]
    for r in roots:
        if not r.is_dir():
            raise SystemExit(f"kgspin-mcp: --allow {r}: not a folder")
    out = resolve(a.output_dir, roots[0]) if a.output_dir else roots[0] / ".kgspin-mcp-out"
    bundle_dirs = [resolve(d) for d in a.bundle_dir]
    flow_dirs = [resolve(d) for d in a.flow_dir]
    try:
        policy = PathPolicy(roots, out, readonly_roots=shipped_roots() + bundle_dirs + flow_dirs,
                            allow_hard_links=a.allow_hard_links,
                            state_dir=resolve(a.state_dir) if a.state_dir else None)
        prepare_output_dir(policy.output_dir)   # 0700, owned by you, not group/world-writable, not a link
        policy.out.ready()                      # the key, and the folder's signed marker (or an empty folder)
    except (PathRefused, FileRefused) as exc:
        raise SystemExit(f"kgspin-mcp: {exc}") from None
    return ServerState(policy=policy, catalog=Catalog(policy, bundle_dirs, flow_dirs),
                       store=RunStore(policy.output_dir, allow_model_download=a.allow_model_download,
                                      state_dir=policy.state_dir),
                       limits=Limits(a.max_files, a.max_file_bytes, a.max_total_bytes),
                       allow_model_download=a.allow_model_download)


def main(argv: list[str] | None = None) -> int:
    a = parse_args(argv)
    # stdout carries the protocol: every log line goes to stderr
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, format="kgspin-mcp: %(message)s")
    state = make_state(a)
    print(f"kgspin-mcp {__version__}: reading {', '.join(str(r) for r in state.policy.allowed_roots)}; "
          f"writing {state.policy.output_dir}; key in {state.policy.state_dir}", file=sys.stderr)
    build_server(state).run(transport="stdio")
    return 0
