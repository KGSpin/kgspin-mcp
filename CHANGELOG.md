# Changelog

All notable changes to kgspin-mcp are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [semantic versioning](https://semver.org/).

## [0.1.0]

First release: an MCP server (stdio transport) over kgspin-core 0.3.3 and kgspin-blueprint 0.2.2.

### Added

- 23 tools:
  - bundles and pipelines: `list_bundles`, `list_pipelines`, `describe_bundle`, `validate_bundle`;
  - documents: `add_document` (saves text the assistant fetched, in numbered parts for a long text, with its
    `source_url` recorded as provenance and never fetched), `document_outline`;
  - extraction: `extract`, `extraction_status`, `list_runs`, `cancel_extraction`, `check_determinism`;
  - reading a run: `list_edges`, `list_entities`, `trace_edge`;
  - questions across runs: `entity_neighbours`, `edges_between`, `find_edges`;
  - assistant-proposed extraction: `get_schema_slice`, `check_proposals`;
  - reports and exports: `render_view`, `compare_to_key`, `export_graph`;
  - `server_info`.
- Extraction runs in a separate engine process, resumable by output path, with MCP progress notifications per
  document. Degraded documents (a model did not load) are re-run, never replace a good run, and are marked.
- Document intake: plain text, HTML (inline XBRL included) converted locally with the standard library, and PDF
  with the optional `pdf` extra (text layer only); converted texts carry their original path, sha256 and converter
  in the run records and the report.
- Questions across runs group entities whose names match exactly (NFKC, case folding, spaces trimmed or collapsed)
  within one entity type, across documents: a name match, not entity resolution, and every answer says so.
  `other_candidates` lists near-matching names as a hint only. Without `run_id`, each source file is read from its
  most recent finished run of each result kind.
- Assistant-proposed extraction: `get_schema_slice` gives numbered sentences (a range, capped per call) and the
  schema; `check_proposals` marks proposals `quote_checked` or refused, with reasons, using the engine's evidence
  validator and the bundle's declared types and relationships. Calls for one document and bundle add up into one
  result; the saved files are byte-identical for any order or split of the same proposals, and `verdicts_changed`
  lists every earlier verdict a call changed. Results are labelled assistant-proposed everywhere.
- `render_view`: one deterministic report per view (the graph laid out by the server, an evidence panel, filters
  with shown/total counts, proposed vs checked, answer-key comparison, the assistant's answer with its citations
  checked), shown in hosts with MCP Apps (`ui://kgspin/report`) and saved as a self-contained page that needs no
  network; `compare_runs` shows two or three runs side by side; `mermaid=true` adds a Mermaid preview.
- `compare_to_key`: compare the runs with an answer key the user writes (asserted and `not_asserted` entries) as
  found, missed, false positives, correctly refused and not in key; `scripts/key_from_tsv.py` builds a key from
  tab-separated rows.
- `export_graph`: GraphML and a CSV edge list with sentence and span, safe for spreadsheets and XML readers.
- Cost and network facts (`llm_calls`, `api_key_used`, `engine_network`, with their basis) on every run record and
  run result, derived from the environment given to the engine.
- Run identity includes the kgspin-core and kgspin-blueprint versions, the document-type file's sha256 and the
  models' names and revisions. Edge ids include the evidence sentence's hash. Graph files hold no path and no
  timing, so identical runs write byte-identical graphs.
- An agent skill (`skills/kgspin-extract/SKILL.md`), a paste-ready demo prompt with three invented example
  documents (`examples/`), and a scripted demo session (`scripts/demo_session.py`).

### Security

- `--allow` is required and names the only folders read as documents; `--bundle-dir` and `--flow-dir` folders are
  read only as bundles and pipelines. Folders treated as answer data (hidden, tool output, or named with the whole
  word gold, holdout or sealed, compared after case and width folding) are never read as source documents.
- One path check for every tool argument that names a file or folder; glob patterns are checked on their fixed
  prefix and never follow folder links; refusals quote the path as given, never a resolved path; no result shows
  an absolute path outside the allowed folders.
- One reader for user files (no link followed; one hard link unless `--allow-hard-links`; the open descriptor
  checked again; at most the cap plus one byte read; the bytes read are the bytes used) and one writer for output
  (no write through a link, exclusive random temporary file, fsync, rename). A runtime audit hook in the test suite
  fails any other file access.
- A per-user key outside every allowed folder (`$XDG_STATE_HOME/kgspin-mcp/run-key`, else
  `~/.local/state/kgspin-mcp/run-key`, `--state-dir`; folder 0700, key 0600) signs run records, graphs, check
  records, held proposals and provenance records (HMAC-SHA256); unsigned or changed files are refused. An output
  folder the server did not make (no marker signed with the key) is refused unless empty. The default output
  folder is `.kgspin-mcp-out`, created 0700.
- Caps on files, bytes per file and per call, PDF pages (2,000), PDF time (60 s), the bundle's patterns (10 s per
  call), and `check_proposals` (500 + 500 per call, 5,000 per document, 2,000 characters per field).
- Document text is labelled untrusted; control characters, every Unicode format character and the tag block are
  replaced with U+FFFD in every result, and quotes are compared on that same cleaned text.
- The server itself makes no network call. The engine process gets an environment of exact variable names and the
  model libraries' offline switches unless `--allow-model-download`; an LLM pipeline sends the document text to its
  configured provider.

### Known limits

- `quote_checked` means the quote is in the document, names both entities and the schema allows the pair of types.
  Not checked: that the text states the relationship, its direction, negation, the entity types, that a quote lies
  within one sentence, and that two different names are two different entities.
- Not tested: a real `pypdf` (the PDF timer was tested with a stand-in), a real MCP host, Linux and a
  case-sensitive APFS volume. The two slow tests run the real engine and need the models downloaded once.
