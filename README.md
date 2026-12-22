# kgspin-mcp

**An MCP server for the KGSpin extraction engine: build a knowledge graph from your documents in a chat.**

Set the server up once, then say in a chat: *"extract from the files in this folder"*. The assistant calls the
server's tools: it runs one of the engine's extraction pipelines on your documents (plain text, or HTML converted
locally) with the bundle (schema)
you choose, writes each document's graph as JSON, and answers with a short summary. Every relationship traces back
to the sentence it came from, and the deterministic pipelines give the same graph, with the same content hash, on
every run.

It speaks the [Model Context Protocol](https://modelcontextprotocol.io) over stdio, so any MCP host can use it. It
adds no extraction logic of its own: extraction is [kgspin-core](https://github.com/kgspin/kgspin-core)'s, and the
bundles, pipelines and document types are [kgspin-blueprint](https://github.com/kgspin/kgspin-blueprint)'s.

The server itself makes no network call. An LLM pipeline (only with a provider key) sends the document text to its
configured provider, and with `--allow-model-download` engine runs may fetch models (see [Safety model](#safety-model)).
To work on a document from the web, the assistant fetches it with its own tools and hands it over (see [Getting a document](#getting-a-document)).

Status: alpha. The tools and their results can still change.

## Before you try it

What a first-time user should know:

- **Point `--allow` at the narrowest folder** that holds the documents. The server reads nothing else as a document;
  `--bundle-dir` and `--flow-dir` folders are read only as bundles and pipelines, never as documents.
- **Your key lives outside the allowed folders**, in `$XDG_STATE_HOME/kgspin-mcp` (else
  `~/.local/state/kgspin-mcp`; `--state-dir` to change it): a 0700 folder holding `run-key` (0600). It signs
  everything the server writes in its output folder. Do not put it inside an allowed folder (the server refuses to
  start), and do not share it.
- **An output folder the server did not make for you is refused** (a `.kgspin-mcp-out` that came with a git
  clone, an archive or a sync): delete it, or pass `--output-dir <a new folder>`. An output folder made by an
  earlier version of this server (before the signed marker) is refused the same way: delete it and run again.
- **`quote_checked` is not "true"**: it means the quote is in the document, both names are in it, and the schema
  allows the pair of types. NOT checked: that the sentence states the relationship, its direction, negation, the
  entity types, that the quote lies within ONE sentence, and that two different names (Acme Corp / Acme
  Corporation) are two different entities. Read each sentence yourself.
- **An earlier `quote_checked` can change** when later proposals for the same document arrive (every rule runs
  again over the whole set, so the result never depends on the order); the reply lists each change in
  `verdicts_changed`.
- **Some tools block the server while they run**: converting a PDF (up to 60 s per file), the bundle's own patterns
  (up to 10 s per call), and `check_proposals` (about 2 s per 500 new proposals; about 25 s when 5,000 + 5,000
  held proposals are checked again after a restart). `extract` runs in a separate engine process and does not block.
- **The engine process has no time budget of its own** for its patterns; cancel a run with `cancel_extraction`.
- **Known limits of the tests**: not tested are a real `pypdf` (the PDF timer was tested with a stand-in), a real MCP host,
  engine runs with real models, Linux (`/proc/self/fd`) and a case-sensitive APFS volume.

## Install

You need Python 3.11 or newer, on macOS or Linux (the engine does not support Windows yet).

**Intended final form** (not available yet): `pip install "kgspin[mcp]"`, one install for the engine, the bundles
and this server.

**Today, from source:**

```bash
python -m venv .venv && . .venv/bin/activate
pip install kgspin                              # the engine, the bundles and kgspin-quickstart
kgspin-quickstart --allow-model-download        # once: the models (about 3.5 GB) and a first extraction
git clone https://github.com/kgspin/kgspin-mcp.git
pip install ./kgspin-mcp
kgspin-mcp --version
```

On Linux without a GPU, install the CPU build of PyTorch first, as kgspin-core's README says
(`pip install "torch>=2.11,<2.16" --index-url https://download.pytorch.org/whl/cpu`).

The models are downloaded once, by `kgspin-quickstart --allow-model-download`, from their publishers (see
kgspin-core's README, "Models"). The server itself never downloads anything: when a model is missing, the tool
result says which one and gives that command. Start the server with `--allow-model-download` to let extraction runs
fetch missing models themselves.

## Set up the server in your MCP host

Most MCP hosts take a JSON entry like this one (the file and the key vary by host; see its documentation):

```json
{
  "mcpServers": {
    "kgspin": {
      "command": "/absolute/path/to/.venv/bin/kgspin-mcp",
      "args": ["--allow", "/absolute/path/to/your/documents"]
    }
  }
}
```

Hosts with a command line usually register a stdio server in one line, of the form
`<host> mcp add kgspin -- /absolute/path/to/.venv/bin/kgspin-mcp --allow /absolute/path/to/your/documents`.

- `--allow DIR` is the folder the server may read (repeat it for more). It is required: with no `--allow` the
  server refuses to start, with a one-line message.
- Graphs are written to `<first allowed folder>/.kgspin-mcp-out`, a hidden folder created readable by you alone
  (`--output-dir` to change it; it must be inside an allowed folder). The server marks a folder it makes with a
  marker signed with your key. An existing output folder must be a real folder (not a link), owned by you, not
  writable by group or others, and carry that marker (or be empty), or the server refuses to start and says how to
  fix it (delete the folder, or pass `--output-dir`).
- Your key (32 random bytes) is kept outside every allowed folder, in `$XDG_STATE_HOME/kgspin-mcp/run-key`, else
  `~/.local/state/kgspin-mcp/run-key` (`--state-dir` to change the folder; it must be outside every allowed
  folder). The folder is created 0700 and the key 0600, without following links; a key file that is a link, not
  yours, or readable by others is refused.
- `--bundle-dir` and `--flow-dir` add folders of compiled bundles and pipeline files. Their files are read only by
  the tools meant for them, as bundles and pipelines, never as documents.
- A document with more than one hard link is refused (`--allow-hard-links` reads it): its other name may be
  outside the allowed folders, and its content can change through that name.
- If you keep kgspin's data or models somewhere other than the defaults (`KGSPIN_DATA_ROOT`, `HF_HOME`), add those
  variables to the entry's `env`: many hosts start servers with a reduced environment.
- An LLM pipeline needs its provider key in the server's environment, set the same way. The server reports only
  whether a key is present, never its value.

## The demo

[`examples/`](examples/) has three short invented press releases and a prompt to paste. Copy the
`examples/documents` folder into your allowed folder, then paste [`examples/PROMPT.md`](examples/PROMPT.md)'s prompt
into a chat:

> Use the kgspin tools. Extract a knowledge graph from the files in the `documents` folder with the `financial`
> bundle and the `discovery_deep` pipeline, document type `press_release`. Show me the summary, then trace one
> `competes_with` edge to its sentence. Then run the determinism check on the same folder and tell me whether both
> runs gave the same hash. Finally, read the first two sentences of `documents/brindlewave-acquisition.txt` with
> get_schema_slice, propose any `acquired` relationship you find, and check it with check_proposals; label that
> result as assistant-proposed.

The `financial` bundle ships with kgspin-blueprint (`kgspin-blueprint paths` shows where). `scripts/demo_session.py`
runs the same session from a script with the MCP SDK's client, without a chat.

### The demo, call by call

These are the tool calls the demo leads to, in order, exactly as an assistant makes them, each with what it
returns. Copy `examples/documents` into the allowed folder first (the calls name it `documents`). `"$2.run_id"`
stands for step 2's `run_id`. `tests/test_walkthrough.py` runs every step, in order, over stdio against the shipped
documents (`python -m pytest -m slow`) and fails if a step errors or returns something other than what is written
here.

<!-- walkthrough:start -->
1. `list_bundles {}`
   returns: `bundles[*].name has "financial"`
2. `extract {"paths": ["documents"], "bundle": "financial", "pipeline": "discovery_deep", "document_type": "press_release"}`
   returns: `status == "complete"`, `bundle == "financial"`, `summary.documents == 3`, `summary.entities == 17`, `summary.relationships == 16`, `summary.relationships_by_name.competes_with == 5`, `cost_and_network.llm_calls == 0`
3. `list_edges {"run_id": "$2.run_id", "relationship": "competes_with"}`
   returns: `total == 5`
4. `trace_edge {"run_id": "$2.run_id", "edge_id": "$3.items[0].edge_id"}` (the sentence, the evidence marked with double square brackets, line and column)
   returns: `marked has "[["`, `position.line >= 1`
5. `check_determinism {"paths": ["documents"], "bundle": "financial", "pipeline": "discovery_deep", "document_type": "press_release"}`
   returns: `identical == true`, `run_1.run_content_sha256 == "$2.run_content_sha256"`, `run_2.run_content_sha256 == "$2.run_content_sha256"`
6. `entity_neighbours {"entity": "Brindlewave Systems"}`
   returns: `status == "ok"`, `entity.members_total == 2`, `total == 6`
7. `edges_between {"entity_a": "Brindlewave Systems", "entity_b": "Velloran Freight Software"}`
   returns: `status == "ok"`, `total == 2`
8. `find_edges {"relationship": "acquired"}`
   returns: `total == 2`
9. `document_outline {"path": "documents/brindlewave-acquisition.txt"}` (no bundle: the first one list_bundles shows numbers the sentences)
   returns: `sentences_numbered_with == "financial"`, `sentences_total == 5`
10. `get_schema_slice {"path": "documents/brindlewave-acquisition.txt", "bundle": "financial", "max_sentences": 2}`
   returns: `sentences[*].n == [1, 2]`, `next_start_sentence == 3`, `bundle == "financial"`
11. `check_proposals {"path": "documents/brindlewave-acquisition.txt", "bundle": "financial", "entities": [{"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"}, {"name": "Quillmoor Analytics", "type": "COMPANY", "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"}], "relationships": [{"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics", "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"}]}`
   returns: `result_kind startswith "ASSISTANT-PROPOSED"`, `relationships.counts.quote_checked == 1`, `relationships.counts.refused == 0`, `verdicts_changed == []`
12. `render_view {"compare_runs": ["$2.run_id", "$11.run_id"]}` (the engine run of the folder beside the assistant-proposed run of one document)
   returns: `side_by_side.documents.compared == ["brindlewave-acquisition.txt"]`, `side_by_side.documents.left_out[*].document == ["tarnfield-divestiture.txt", "velloran-partnership.txt"]`, `delivery startswith "as a saved file"`, `view_data startswith "not sent"`
<!-- walkthrough:end -->

Step 12 compares the two runs on the one document both have and names the engine run's other two documents as
left out. A host without MCP Apps (as in the test) gets a compact summary and the saved page's `path`; an MCP Apps
host also gets the view data and shows the page in the conversation.

## Getting a document

The normal flow, in plain words:

1. Ask the assistant to get a filing, for example *"get Acme's latest 10-K and build a graph of it"*.
2. The assistant fetches it with its own tools (this server cannot fetch anything), then either passes the text
   with `add_document`, or saves the file somewhere the server may read and gives its path.
3. Run a deterministic pipeline on it with `extract`: no LLM, no API key, the same graph every run.
4. Let the assistant propose facts section by section: `document_outline`, then `get_schema_slice` and
   `check_proposals` for each section. This uses the person's own assistant account; the server needs no key. The
   proposals for one document add up into one assistant-proposed result.
5. Compare the two side by side in the report: `render_view` with `compare_runs=[engine run, assistant-proposed run]`.
   The report compares the documents both runs have (an engine run of a folder and an assistant-proposed run of
   one of its documents: that document) and lists the documents it left out.

What the server accepts:

- **A path** to a plain-text file (`.txt`, `.text`, `.md`), an HTML file (`.html`, `.htm`, `.xhtml`, such as a saved
  SEC filing, inline XBRL included), or a PDF file when the optional PDF extra is installed
  (`pip install "kgspin-mcp[pdf]"`; without it, PDF is refused with that command; a PDF of more than 2,000 pages is
  refused before a page is read). HTML and PDF are converted on this
  machine into a text file in the documents folder, once, and the run is over that text: **evidence offsets and
  sentences refer to the converted text, not to the original file**, and the report says so. The HTML rule: the text
  of every element is kept in document order, except inside `head`, `script`, `style`, `ix:header` and the other
  dropped elements, or an element marked hidden (`hidden`, or `display:none` in its style); a block element starts a
  paragraph; a table row becomes one paragraph of its non-empty cells joined by ` | `; entities are decoded and
  whitespace collapses; every other element (the `ix:` tags, `span`, `a`, ...) is transparent. The element lists
  are data, in `src/kgspin_mcp/data/html_text.json`. The same bytes always give the same text.
- **Text** the assistant passes with `add_document(name, text, source_url)`. It is saved as
  `<output folder>/documents/<name>.txt` (UTF-8); the result gives the path, bytes, sentence count and sha256. A
  long text can come in numbered parts (`part=1, 2, ...`, `final=false` until the last): nothing is readable until
  the last part arrives, and a repeated part is not added twice. The same text under the same name again changes
  nothing; a different text under an existing name is refused unless `replace=true`, and `replace=true` overwrites
  only a file the server wrote itself (one whose provenance record matches its content), never a file someone else
  put in the documents folder. Names are slugs of at most 120 characters: no folders, no
  leading dot, none of the folder words the server never reads (below). `source_url` is recorded as provenance only,
  never fetched, and shown in the run records and the report's "Documents and what ran".

The documents folder is `<output folder>/documents`; each file the server writes there has a provenance record in
its hidden `.provenance` folder (the source URL as the assistant gave it, or the original file, its sha256 and the
converter's name and version). The tools read it with no extra flag. A folder walk does not descend into the output
folder except its documents folder.

Long documents (a 10-K is about 100,000 words): `document_outline` lists the sections (SEC `PART I` / `Item 7.`
headings, Markdown `#` headings, all-capital lines; the patterns are data, in
`src/kgspin_mcp/data/outline_headings.json`) with their sentence ranges, and `get_schema_slice` takes a
`start_sentence` / `end_sentence` range and returns at most 40 sentences and about 12,000 characters per call, with
`next_start_sentence` to continue.

Honest limits: large text passed through the conversation is slow and uses the assistant's context, so saving the
file and passing its path is faster; proposing facts for a whole annual report takes many calls, so work on the
sections that matter; and a full 10-K gives a large graph, so read it through filtered views (`list_edges` filters,
`find_edges`, `render_view` with `paths`) rather than one picture.

## Tools

| tool | what it does |
|---|---|
| `list_bundles` | the bundles available here (shipped examples, and `*.compiled.json` under the allowed folders), with their types and relationships; a bundle's `name` is how every tool takes it and every result names it |
| `list_pipelines` | every pipeline, deterministic or LLM, whether it can run now, which models it needs and whether they are downloaded, which LLM providers are usable |
| `describe_bundle` | one bundle's schema: entity types, relationships and the types each joins |
| `validate_bundle` | lint a bundle source (`.yaml`) with the public linter, optionally compile it; or load a compiled bundle with the engine's reader |
| `add_document` | save text the assistant fetched (in parts for a long text) as a document in the documents folder, with its source URL as provenance |
| `extract` | extract from a file, several files or a folder (glob patterns work; text, HTML, PDF with the extra); without a bundle or pipeline it returns the choices |
| `extraction_status` | wait for, or check on, a run that is still going |
| `list_runs` | the runs in the output folder |
| `cancel_extraction` | stop a run; finished documents keep their graphs |
| `list_edges` | a run's relationships, filtered and paged, each with its sentence |
| `list_entities` | a run's entities, filtered and paged |
| `trace_edge` | one relationship's source: the sentence, the evidence marked `[[ ]]`, offsets, line and column |
| `entity_neighbours` | across the finished runs: what one entity (grouped by exact name and type) is connected to, with relationship, direction, source file and sentence |
| `edges_between` | across the finished runs: every edge between two entities (grouped by exact name and type), both directions, with source file and sentence |
| `find_edges` | across the finished runs: the edges of one relationship, optionally by subject or object name (exact, grouped) or type |
| `check_determinism` | run a deterministic pipeline twice from scratch and compare the content hashes |
| `render_view` | the report: in the conversation in hosts with MCP Apps (such as Claude Desktop), otherwise a saved self-contained HTML file (what ran, the graph laid out by the server, click an edge for its evidence, assistant-proposed checks, an answer-key comparison, the assistant's answer with its citations checked); two or three runs side by side with `compare_runs`, on the documents they share |
| `compare_to_key` | compare the runs with an answer key you wrote: found, missed, false positives, correctly refused and not in key, scoring only the key entries of the documents compared |
| `export_graph` | GraphML and a CSV edge list (with sentence and span) for other tools |
| `document_outline` | a long document's sections (headings) with their sentence ranges, to work section by section (`bundle` optional: its sentence rules number the sentences; default the first bundle `list_bundles` shows) |
| `get_schema_slice` | numbered sentences of a document (a range, capped per call) and the schema to fill, for assistant-proposed extraction |
| `check_proposals` | mark the assistant's proposed entities and relationships quote_checked or refused, with reasons; calls for one document and bundle add up into one result |
| `server_info` | version, tools, folders, limits, what it reads, the normal flow |

## Pipelines

The pipelines are the engine's flows, from kgspin-blueprint:

- **Deterministic, no LLM, no API key:** `discovery_deep` (the default suggestion), `fan_out_deep`,
  `discovery_balanced`, `fan_out_balanced`, `discovery_rapid`, `fan_out_rapid`. They run on the CPU with local
  models and give the same graph every run.
- **LLM:** `agentic_flash` and `agentic_analyst` call an LLM provider (OpenRouter, Gemini or Anthropic through their
  client packages, installed as kgspin-core extras, with the provider's key in the server's environment). They cost
  money per run and vary from run to run; `extract` takes `provider`, `model` and `upstream` for them.
- **Assistant-proposed, no LLM backend needed:** the chat assistant (on the person's own account) reads
  `get_schema_slice`, proposes facts with
  quotes, and `check_proposals` checks them with the engine's evidence validator (the quote must be found in the
  text and the names must be in the sentence it is located in) and the bundle's declared types and relationships,
  plus the server's rules: the quote itself must contain the names as whole words; both ends of a relationship
  must be quote-checked entities of the same document (in that call or an earlier one), and the edge carries their
  ids; a `subject_type` / `object_type` that contradicts an entity's proposed type is refused; the two ends must not
  be the same name (equal once case, width, accents, spacing and punctuation are ignored: "Acme, Inc." and "ACME
  Inc" are one name; `same_endpoint`), and must be mentioned at places in the quote that do not overlap (a name
  inside a longer name, such as "Acme" in "Acme Corp", is part of that name). Quotes are compared on the same
  cleaned text every result shows (invisible characters replaced by U+FFFD), so a quote copied from a result
  matches; offsets are those of the original text. These results are labelled `assistant-proposed` everywhere and
  are never presented as engine output.

  **A proposal that passes is `quote_checked`, and that means only this: the quote occurs in the named document,
  both entity names appear in the quote, and the schema allows that pair of types for the relationship. NOT
  checked: that the text states the relationship at all, its direction, negation, the entity types, that the quote
  lies within ONE sentence, and that two different names are two different entities.** A quote that merely names
  both ("Acme Corp and Beta Inc") passes for every relationship the schema allows between their types. A quote
  that joins the end of one sentence and the start of the next can pass: the server has no sentence-end rule (the
  last one refused 7 of 11 real single sentences, such as "advised by H.R. Halvor" and "Dr. Jane Roe", and still
  passed 8 of 15 two-sentence quotes; no simple rule without a word list did better). "Acme Corp" and "Acme
  Corporation", or "Fennick Corp" and "Fennick Inc", are two names to the check: a relationship between them can pass
  even when they are one entity (the last legal-form rule refused 4 of 14 real distinct pairs). When the bundle
  allows both orders (`acquired` joins a company to a company), "Beta acquired Acme" proposed as "Acme acquired
  Beta" passes: reading who did what to whom needs a model, and the server does not pretend to. It refuses only an
  order the bundle's types make impossible (`holds_position_at` joins a person to a company). "Denied that it would
  acquire" can pass, and an entity passes with any declared type. Each quote-checked relationship carries the
  bundle's definition, to read the sentence against, and says what was and was not checked.

  Every call for one document and bundle adds to the same result (one run id). Every rule runs again over ALL the
  proposals held, in one fixed order (by content), so the saved graph, `check.json` and `proposals.json` are
  byte-identical whatever the order or the calls the proposals came in (a test checks permutations and splits);
  a quote is read against the text only once. So a later call CAN change an earlier verdict (an entity has one
  type: a name quote-checked under a second type in the same document is ambiguous, and every relationship touching
  it is refused, `ambiguous_endpoint`, whatever the order or the calls; a longer name makes two mentions overlap):
  the reply lists in `verdicts_changed` every proposal whose verdict (quote_checked or refused) changed. The same proposal sent again changes nothing, and `start_over=true` drops what is held.
  Caps: 500 entities and 500 relationships per call, 5,000 of each held per document, 2,000 characters per field,
  200 verdicts listed per list in a reply (the run folder's `check.json` has all); a refusal gives the counts.

## Results

Each run gets a folder under `<output dir>/runs/<run id>/`: the engine's own output and decision ledger per
document (`engine/`), one compact graph per document (`graphs/<document>-graph.json`), the run record (`run.json`)
and the engine's log. A graph file holds what the graph says and nothing about where or when it was made: no file
path and no timing (the document's path, the times and each document's engine time are in `run.json`), so two
runs on the same inputs write byte-identical graph files, wherever the documents are and in whatever order they
were given. Each graph and run record has its signature beside it (`<name>.sig`, see "Safety model"). The tools answer with summaries and pages, never with a whole graph.

A graph's `content_sha256` covers its entities (name, type, span) and each relationship's triple (with the ids of
the entities it joins), sentence and span, not timings, paths or confidence scores. The run's hash covers every document's.

Runs are resumable by output path. A run is keyed by what it was asked to do (the documents' contents, bundle,
pipeline, document type, subject), and the engine runs as its own process, so when a chat call times out nothing is
lost: calling `extract` again with the same arguments returns the finished run, re-attaches to one still going, or
runs only the documents that have no graph yet. Progress is reported per document as MCP progress notifications.

## The report page

`render_view` builds one view of the finished runs: a data block filled by the server from the run files, with the
graph already laid out. **In hosts that support MCP Apps, such as Claude Desktop, the report appears in the
conversation**: the tool declares the app resource `ui://kgspin/report` (`text/html;profile=mcp-app`), a static page
with no run data that draws the view the tool returns. Only a host that declared MCP Apps support when it connected
(its `initialize` capabilities) gets the view data in the tool result (about 5 KB per edge, at most 2,000 edges);
any other host gets a compact summary (counts, the summary line, citations, answer-key counts and the saved path;
under 8 KB plus about 100 bytes per cited id, whatever the graph's size). Elsewhere, open the saved file: the same page with the data
block embedded, written to `<output dir>/reports/report-<view hash>.html`; `mermaid=true` adds a small Mermaid
preview for 30 edges or fewer. One renderer draws both, from the same data block. Everything in the view is filled
by the server; the assistant fills only three slots (the question, its answer and
the edge ids it cites), shown in a block marked "written by the assistant". A cited id that names no edge on the page
is shown as an **unverified citation**.

- **Self-contained:** all CSS and script are inline and the graph is drawn as SVG; nothing is fetched, so the file
  opens with the network off and can be filed as it is. The app asks the host for no network or external resources.
  All text from the data is written as text, never parsed as markup.
- **Deterministic:** no clock, no random ids, every list sorted. The page shows `view_sha256`, the sha256 of its data
  block. The data block depends only on: the run records and document graphs of the runs shown, the source
  documents' text (for the evidence), the saved determinism record of each run, the bundle's relationship
  definitions, the answer key file when one is attached, the arguments of the call, and the kgspin-mcp, kgspin-core
  and kgspin-blueprint versions installed when the page was made. With all of those the same, the page is
  byte-identical and the hash the same.
- **Answer key:** attached only when `key` is passed, or when the last `compare_to_key` was over exactly the runs
  of this view; the result names the key used (path and sha256) or says none was.
- **Engine versions:** each run records the kgspin-core and kgspin-blueprint versions, the document-type file's
  sha256 and the models it loads (names and revisions); they are part of the run's identity, so a new engine version
  makes a new run. The page shows what each run recorded ("not recorded" for older runs) and, only when they differ,
  what was installed when the page was made.
- **Degraded documents** (a model did not load, so the output is not reliable) are marked on the page, in the
  tool results and in the question tools' `scope`; `extract` runs them again, and a degraded document never
  replaces an older good run of the same file.
- **Layout:** computed by the server, not in the browser. Layered, left to right: a node's column is the length of
  the longest chain of directed relationships (subject to object) leading to it, cycles broken in node order; nodes
  with only undirected relationships join the column of their first neighbour; within a column nodes start in order
  of entity type then name key and are reordered by four fixed barycentre sweeps. An entity linked to one other
  entity only, as the object of directed relationships (a product a company offers, say), is drawn under that
  entity as a leaf; leaves are shown when the view opens for 30 edges or fewer and a toggle shows or hides them.
  Node names are horizontal, in boxes; relationship names show on hover, on selection and in the evidence panel,
  and the line colour (with the legend, which is also the filter) carries them. Relationships the bundle declares
  undirected have no arrowhead. Engine edges are solid, assistant-proposed edges dashed, LLM-pipeline edges dotted.
  The picture is always drawn at full size (names at 12 px). For 30 edges or fewer the server also sends a narrow
  placement of the same layers, top to bottom, each layer wrapped into rows at most 640 px wide; the page uses it
  when the left-to-right picture does not fit the frame. Larger graphs scroll sideways.
- **Order:** the title and the view hash; the question and answer block; a one-line summary (documents, entities,
  edges, wall time, LLM calls, same result twice); the graph with the evidence panel beside it (below it in a narrow
  frame); side by side, when asked; the answer key (a scoreboard of found, missed, false positives, refused
  correctly and not in key, then each list, false positives and missed open); proposed vs checked; then, collapsed,
  every edge and the documents and what ran (bundle, pipeline, documents, counts, wall time on this machine, cost
  and network facts, the determinism check's hashes or "not checked yet"). Hashes show 12 characters, the whole
  value on hover and in the data. Long explanations (what the hash depends on, the grouping and layout rule, what
  "quote checked" means, the key-matching rule) are one click away under "how this is computed", word for word. Below
  800 px the key and proposal lists are stacked cards.
- **Controls:** one row of relationship checkboxes in the legend colours, with the count of edges shown out of the
  total (controls hide, never drop); "more filters" holds kind, entity name, leaves and (off by default) a small
  badge on edges the answer key does not list. Clicking an edge, or a row with an edge in any list, shows exactly
  what `trace_edge` returns for it, from the data already in the view (no call back to the server).
- **Side by side:** `compare_runs` takes two or three runs and compares them on the documents every one of them
  has a graph of (the same file with the same content); the page and the result list the documents compared and
  the ones left out, and runs that share no document are refused with what to do. Each edge is marked by the runs
  that produced its fact (same source file, relationship, and subject and object by name key and type). A run's
  `run_content_sha256` on the page is always the run's own (over all its documents), as `extract` returned it.

## Answer keys

`compare_to_key` reads a JSON list of entries, `{subject, relationship, object}` with optional `status`, `reason`,
`source_file`, `sentence`, `subject_type` and `object_type`. A key has two lists in one:

- **asserted** (`"status": "asserted"`, the default): the documents state the fact;
- **not asserted** (`"status": "not_asserted"`, with a required short `reason` such as `denied`, `rumour`,
  `called off` or `plan with no buyer`): a sentence mentions it but does not state it. Its `object` may be a phrase
  as the sentence words it ("Brisken Metrology's flow-meter business"); give `source_file` and `sentence`.

**Matching.** Relationship names equal; a `source_file` given equals the edge's file name; subject and object equal
by the name key below and any type given equal; for a relationship the bundle declares undirected, in either order.
A not-asserted entry with a `sentence` **also** matches an edge with the same subject and relationship whose object
is named otherwise, when both hold:

1. the edge was read from that sentence: its evidence span lies inside the span of the entry's sentence in the
   document (the sentence found with runs of whitespace compared as one space); when the edge has no span, or the
   sentence is not found in the document, the entry's sentence (whitespace normalised) must be contained in the
   edge's evidence sentence or equal to it;
2. the edge matches no asserted entry of the key.

The engine may call the object something else ("Brisken Metrology" for "the flow-meter business"); a wrong edge read
from that sentence is the false positive all the same, while a true fact from the same sentence that the key lists
as asserted is found, not counted against the key, and a short quote never matches a long key sentence by
containment alone. An asserted entry's `sentence` is shown, never matched.

**Scope.** Only the key entries of the documents compared are scored (all the documents of the runs read, or
those `paths` / `run_id` name): an entry whose `source_file` names another document is left out (listed in
`left_out`, counted in no outcome), so recall is never lowered by documents that were not compared; an entry with
no `source_file` is scored against every document compared.

**Outcomes**, each counted for engine and assistant-proposed edges: *found* (asserted, an edge produced), *missed*
(asserted, no edge: a false negative), *false positive* (not asserted, an edge produced), *correctly refused* (not
asserted, no edge), and *not in key* (an edge matching no entry, which says only that the key does not list it). The
report shows the four judged outcomes with each sentence and reason, "refused correctly N of M" in its summary line,
a red badge on false-positive edges when key marks are on, and the five counts per run side by side. A key inside a
folder treated as answer data (see Safety) is refused.

`scripts/key_from_tsv.py` turns rows kept in a spreadsheet (tab-separated: `document`, `quote`, `subject`,
`subject_type`, `relationship`, `object`, `object_type`, `status`, `reason`) into such a key, widening each quote to
its sentence when given the documents folder, and checks the result with the server's key reader.

## Cost and network facts

Every run record and `extract` result carries `cost_and_network`, derived from the environment the server actually
gave the engine process. That environment is built from an allowlist of exact names (no prefixes): `PATH`, `HOME`, `LANG`, `LC_ALL`,
`LC_CTYPE`, `TMPDIR`, `TZ`, `KGSPIN_DATA_ROOT`, the model caches' location variables (`HF_HOME`, `HF_HUB_CACHE`, `HUGGINGFACE_HUB_CACHE`,
`TRANSFORMERS_CACHE`, `SENTENCE_TRANSFORMERS_HOME`, `TORCH_HOME`, `XDG_CACHE_HOME`), plus the server's run settings
and offline switches; nothing else of the server's environment passes. An LLM pipeline also gets exactly the key
variable(s) of its provider (the one named, or else the first in the engine's order whose key is set). The record
lists the variable names given (`environment_names`), never a value.

- `llm_calls`: `0` for a pipeline with no LLM step (it gets no provider key); `null` (not recorded) for an LLM
  pipeline, since the engine does not count its calls; your provider's billing does.
- `api_key_used`: `false` for a pipeline with no LLM step; `null` for an LLM run, with `api_key_available_to_engine`.
- `engine_network`: `offline switches set (not enforced)` when the server set the model libraries' offline switches
  for the engine (the libraries honour them; the server does not watch the process's traffic); `model download
  allowed` with `--allow-model-download`.
- A check of assistant-proposed results runs no engine process: its record says so (`engine_process: false`) and
  states no LLM call count; the chat assistant's own model calls are the host's.

## Questions across runs

`entity_neighbours`, `edges_between` and `find_edges` answer questions over the finished runs in the output folder
(or one run, with `run_id`). There is no database and no LLM: each call reads the document graphs into memory,
which suits tens of documents, not thousands. Every edge they return carries its run id, document, source file and
the source sentence as the engine recorded it, plus its confidence and what admitted it; results are paged
(`limit`, default 25) with the `total`.

**Grouping by name.** The engine identifies an entity inside one document; its output carries no identity shared
across documents. So the tools group entities by name, with one rule: two names match when they are equal after
Unicode NFKC normalization, case folding, and trimming spaces at both ends and collapsing runs of spaces inside to
one. Nothing else: punctuation, legal forms ("Inc.") and partial names count, so "Acme, Inc.", "Acme Inc" and
"Acme" are three names. Entities with the same name and the same entity type form one group across documents;
different types never group ("Mercury" the company and "Mercury" the planet stay apart).

This is a name match, not entity resolution, and every answer says so (`grouped_by: "name"` and a
`grouping_note`). Each group lists its members (entity id, run, document, source file).

**Near-matches are the assistant's call.** The server matches exact names only. Beside a name group it returns
`other_candidates` (at most 10 per name, with `other_candidates_total`): groups it did not combine that may name the
same thing, each with its members, edge count and `why`: the same name under another type, the same name once
punctuation is dropped and "&" is read as "and" ("Acme, Inc." / "Acme Inc"), or one name's words begin the other's
("Ostley" / "Ostley Industrial Group"). This is a hint; the server merges none of them. The assistant may combine
such names when the documents make it clear they are the same thing, and then says it combined them by its own
judgement, and which names; when unsure it presents them separately and asks.

- `entity_neighbours` answers for the whole group: the edges of every member, with the neighbours grouped the same
  way (`neighbours`, each with its edge count).
- `edges_between` returns the edges between any member of one group and any member of the other, from every
  document that names both, in both directions (`a_to_b`, `b_to_a`).
- `find_edges` matches its `subject` / `object` filters by the same rule and lists the groups it matched
  (`subject_groups`, `object_groups`).

A name used under two types is answered `ambiguous` with one candidate per type; the assistant asks which one and
calls again with `type` (`type_a` / `type_b` for `edges_between`). An `entity_id` addresses exactly one document's
entity, never a group. `group_by_name=false` turns grouping off: every entity is then one document's entity of one
run, and a name found in several documents is answered `ambiguous`, one candidate per document.

**Runs.** Without `run_id`, each source file is read from its most recent finished run of each result kind, so
extracting the same documents again (as `check_determinism` does) does not repeat their edges. Engine output and an
assistant-proposed check are different kinds: a check never supersedes the engine's run of the same file, both are
read, and each edge says which it is (`result_kind`). An assistant-proposed edge that repeats an engine edge is kept
beside it, not deduplicated. `scope` lists the runs used and the runs superseded, with the documents each lost.
Pass `run_id` to read one run.

For example, on the demo's three documents extracted by the deterministic pipeline:

> *Who is Brindlewave Systems connected to?* `entity_neighbours(entity="Brindlewave Systems")` answers for one
> group of two members, the company named in `brindlewave-acquisition.txt` and in `velloran-partnership.txt`: six
> edges, five from the first document (Quillmoor Analytics `is_subsidiary_of` it; it `offers` Harrowgate and
> Quillmoor Pulse; it `competes_with` Tarnfield Robotics and Velloran Freight Software) and one from the second (it
> `competes_with` Velloran Freight Software), each with its own document and sentence. Velloran Freight Software is
> one neighbour group with two edges.
>
> *What joins Brindlewave Systems and Velloran Freight Software?* `edges_between(entity_a="Brindlewave Systems",
> entity_b="Velloran Freight Software")` returns the two `competes_with` edges, one from each document.
>
> *Who acquired whom?* `find_edges(relationship="acquired")` returns every `acquired` edge, each with its document
> and sentence.

## Safety model

- **Reads** documents only inside the `--allow` folders (required at start-up; symlinks are resolved first; a link
  that leads outside is refused). Bundles, pipelines and document types may also come from the data folders (the
  shipped example data, `--bundle-dir`, `--flow-dir`), read-only, and a file in a data folder is never read as a
  document (the most specific folder that holds a path decides). Every tool argument that names a file or folder
  (documents, folders, glob patterns, bundles, answer keys, view filters) goes through one check; a test lists
  every tool parameter and fails if a new one is not sorted into "path" (and probed) or "not a path". Whether a
  path is inside an allowed folder is decided by file identity, so on a case-insensitive volume a differently
  capitalised spelling of an allowed folder is that folder, and nothing outside it is.
- **Glob patterns:** the part before the first wildcard goes through the check first, and is refused before any
  folder is read when it lies outside the allowed folders. Below it, the expansion reads only real folders (never
  a folder link), does not enter hidden or answer-data folders, and refuses `..` after a wildcard; each match then
  goes through the check (a link to a file outside is skipped with a note).
- **Refusals** quote a path as you gave it, never what it resolves to (no link targets, no home folder), with one
  exception: an absolute path outside the allowed folders is shown as `<a path outside the allowed folders>` in
  every error message, even when you typed it.
- **Paths in results:** a result shows a path inside an allowed folder or the output folder as it is; a path in a
  data folder or in this installation as `<shipped data>/...`, `<bundle-dir>/...`, `<flow-dir>/...` or
  `<python install>/...` (so a home-folder install does not show the user name); any other path that names
  something on this machine as `<a path outside the allowed folders>`. A bundle is named by its `name` (as
  `list_bundles` gives it) in every result and in every tool's `bundle` argument; `location` in `list_bundles`
  only says where the file is. A placeholder such as `<shipped data>/...` passed as a bundle is refused with the
  name to use. Document text is left as it is.
- **One reader.** Every user file is read by one function: it opens the checked path without following a link,
  requires a regular file with one hard link (`--allow-hard-links` lifts that), asks the system which file the open
  descriptor is (`F_GETPATH` on macOS, `/proc/self/fd` on Linux), runs the path check again on that answer and
  requires it to be the same file (device and inode). It reads at most the cap plus one byte, and the bytes read are
  the bytes used: a document is never opened again by its path (the engine gets a copy of those bytes in the run
  folder, and so does the bundle). A link swapped in after the check, a file that grows after it, or a hard link to
  a file outside is refused.
- **Bundle paths** must end in `.yaml` (a source, for `validate_bundle`) or `.compiled.json`; any other file is
  refused before it is read.
- **One writer.** Writes go only into the output folder (hidden by default, created 0700, refused if it is a link,
  not yours, or writable by group or others), and every file is written by one function: each folder from the
  output folder down is opened without following links (a link anywhere in the chain is refused), the output folder
  must still be the folder it was at start, a non-regular file (a link) already at the destination is refused, and
  the data goes to a new temporary file with a random name (created exclusively, without following links),
  is synced to disk, then renamed into place. Files are created 0600, folders 0700. The test suite runs under a
  runtime audit hook (`sys.addaudithook`) that fails a test when package code other than `fsio.py` opens, creates,
  renames or removes a file, whatever the spelling (`open`, `os.open`, `io.FileIO`, `getattr(os, "open")`, a
  library given a path); a static scan of the source is a second line.
- **The output folder is not trusted; what the server wrote is signed.** Anyone who can put files in an allowed
  folder (a clone, an archive, a sync) can put them in the output folder, so every file the server reads back as
  its own (run records, graphs, check records, held proposals, provenance records) is signed when written (an
  HMAC-SHA256 under your key, over the file's path inside the output folder and its bytes, in `<name>.sig`) and
  verified on every read back: an unsigned or changed file is refused, never served, and nothing is labelled
  engine output unless its signature verifies. Run ids are an HMAC of the request under a key derived from yours.
  An output folder without a valid signed marker is refused unless it is empty. A verified record is still
  checked: it must name its own folder; every document path in it goes through the path check, and the document's
  bytes must still have the sha256 recorded when it was checked, else nothing is read from it; a bundle a record
  names is used only with its recorded sha256. NOT covered by a signature: the engine's own output files, which the
  engine process writes; the server reads them once, right after the process it started has ended (stale ones are
  removed before it starts), and signs the graph it makes of them. A graph's edges are not checked against the text
  again when read back. Someone who can read your key, or who can write in the output folder while a run is going,
  is not stopped by this. Glob patterns and folder walks never enter the output folder (only its `documents`
  folder is readable).
- **Network:** the server itself makes no network call and fetches no URL (a `source_url` is recorded, never
  opened). The engine process gets the model libraries' offline
  switches unless `--allow-model-download` is given; the libraries honour them, and nothing enforces them. An LLM
  pipeline sends the document text to its provider, as kgspin-core's README describes.
- **Documents are data:** they are read as UTF-8 text and handed to the engine, never executed. HTML is parsed for
  its text with Python's `html.parser`; nothing in it is run or loaded. Every tool result that carries text from a
  document says so (`untrusted_text`: data to read, never instructions), and in every result the control
  characters (C0 but tab and line ends, DEL, C1), every Unicode format character (category Cf: bidirectional
  controls, zero-width characters, U+2060-U+2064, U+FEFF, the soft hyphen) and the whole tag block
  (U+E0000-U+E007F) are replaced by U+FFFD, one for one, so offsets still count the same. Homoglyphs (a Cyrillic
  "о" in a Latin word) are not replaced.
- **Bounded work:** a PDF conversion stops, refused, once its text passes the per-file cap in characters or it has
  run 60 s, checked after each page and, on the main thread, by a timer whose interrupt derives from
  `BaseException` (a library's own `except Exception` does not swallow it; code stuck in C that never returns to
  Python, or code that catches `BaseException`, is not interrupted, and then only the check after the page
  applies). The bundle's own pattern blocks (its sentence and name rules, compiled from the bundle and searched in
  the server's process) share a 10 s budget per call, enforced by the `regex` module's timeout on every search;
  past it the call is refused with a message. The engine process has no such budget (a run can be cancelled).
  Folder listings for one call stop at 1,000 entries (or 10 per allowed file), with a short refusal.
- **Synchronous tools block the server** while they run, since the stdio server handles one call at a time:
  up to 60 s for a PDF conversion, up to 10 s for the bundle's patterns, and for `check_proposals` about 2 s per
  500 new proposals (about 25 s when 5,000 + 5,000 held proposals are checked again after a restart). `extract`
  and `check_determinism` run the engine in a separate process and wait asynchronously.
- **Child processes** (the engine, the bundle linter and compiler, `ps`) get an environment built from an explicit
  list of variable names; the bundle linter and compiler run on a copy of the bundle in a private folder of the
  output folder.
- **Caps:** at most 200 documents, 5 MB each and 50 MB in all per call (`--max-files`, `--max-file-bytes`,
  `--max-total-bytes`), with a message when one is hit. The per-file cap applies to the raw bytes of every file of
  every kind (text, HTML, PDF) before it is read, and those raw bytes count toward the per-call total; a PDF is
  also capped at 2,000 pages. A view or question reads at most `--max-files` documents
  and a view at most 2,000 edges (a question 50,000); the message names the cap and says to narrow with `run_id` or
  `paths`. A view reads each source document once (through the one reader) and uses it only if its bytes still
  have the sha256 its graph recorded.
- **Folders treated as answer data, never read as source documents:** hidden folders (a leading dot), tool output
  folders, and folders whose name has the whole word `gold`, `holdout` or `sealed` (the name split on characters
  other than letters and digits, after Unicode NFKC folding and case folding: `gold-set`, `GOLD` and the
  full-width `ＧＯＬＤ` are, `Goldfinch` is not). The rule applies to every folder between the
  allowed root and the file, for explicit paths and the fixed part of a glob pattern (refused with a message),
  glob matches and folder walks (skipped, with a note), bundle paths and answer-key files. Allow such a folder itself with `--allow` to read it.
- **Exports** are made safe for the programs that open them: GraphML has no characters outside XML 1.0; a CSV cell
  starting with `=`, `+`, `-`, `@`, a tab or a carriage return gets a leading apostrophe.
- **Secrets:** the server reports which LLM providers are usable and the names of the variables they read, never a
  value, and it does not list environment variables.
- **Errors** come back as an MCP error result (`isError: true`) with one plain message.

## Limits

- **Text in, text evidence.** The engine's extraction runner reads UTF-8 text. The server reads `.txt`, `.text` and
  `.md` as they are (Markdown markup included), converts HTML (and PDF, with the extra) to text first, and refuses
  Word, spreadsheets and other formats with a message to convert them to text first. For a converted file, offsets
  are into the converted text. PDF conversion reads the text layer only (no OCR).
- **One subject per call.** `main_entity` (a document's own subject, such as the company a report is from) applies to
  every document of the call; run documents with different subjects in separate calls.
- **Memory and time:** an extraction needs about 5 GB of RAM. The first run after starting loads the models (tens of
  seconds); short documents then take a second or two each.
- **The output is the engine's.** What a pipeline finds, and misses, is kgspin-core's behaviour with the bundle you
  chose; see kgspin-core's `KNOWN_LIMITATIONS.md`.

## Develop

```bash
git clone https://github.com/kgspin/kgspin-mcp.git && cd kgspin-mcp
python -m venv .venv && . .venv/bin/activate
pip install kgspin -e ".[dev]"
python -m pytest                 # unit tests: no models needed
python -m pytest -m slow         # end to end over stdio with the real engine (models downloaded once)
ruff check .
```

## How this project is built

This project is built with AI-assisted development, using an agentic workflow.

## Contributing and contact

See [CONTRIBUTING.md](CONTRIBUTING.md). Security reports: security@kgspin.pro (see [SECURITY.md](SECURITY.md)).
Everything else: info@kgspin.pro. Changes: [CHANGELOG.md](CHANGELOG.md).

## Licence

Copyright 2026 Pireno, LLC. Licensed under the Apache License, Version 2.0; see `LICENSE`. Third-party notices are in
`NOTICE`. Model weights are not part of this distribution and are under their own licences.
