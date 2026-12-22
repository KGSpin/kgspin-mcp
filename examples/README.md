# Examples

- [`PROMPT.md`](PROMPT.md): the demo prompt to paste into a chat.
- [`documents/`](documents/): three short invented press releases (invented companies only; no real company and no
  person is named).
- [`mcp-config.json`](mcp-config.json): a generic stdio entry for an MCP host's configuration; replace the paths.
- The bundle: the demo uses `financial`, an example bundle shipped with kgspin-blueprint
  (`examples/financial.compiled.json` in that package; `kgspin-blueprint paths` prints the folder). The
  `twowiki` example bundle works on the same files too, with a different schema.

To run the same session without a chat, from a source checkout: `python scripts/demo_session.py --workdir DIR`
(DIR is a folder the demo may write in; it copies `documents/` there and starts the server over stdio).
