# The one-prompt demo

Set up the server first (README, "Install" and "Set up the server in your MCP host"), with `--allow` pointing at a
folder that holds a copy of this folder's `documents/`. Then paste the prompt below into a chat with the server
connected.

The three documents are short invented press releases about invented companies. The `financial` bundle is a
shipped example of kgspin-blueprint (companies, their offerings, and acquired / divested / competes_with /
is_subsidiary_of / offers relationships).

---

Use the kgspin tools. Extract a knowledge graph from the files in the `documents` folder with the `financial`
bundle and the `discovery_deep` pipeline, document type `press_release`. Show me the summary, then trace one
`competes_with` edge to its sentence. Then run the determinism check on the same folder and tell me whether both
runs gave the same hash. Finally, read the first two sentences of `documents/brindlewave-acquisition.txt` with
get_schema_slice, propose any `acquired` relationship you find, and check it with check_proposals; label that
result as assistant-proposed.

---

A shorter prompt works too: *"extract from the files in the documents folder"*. The server then answers with the
bundles and pipelines to choose from, and the assistant asks you, or picks the deterministic default it suggests.
