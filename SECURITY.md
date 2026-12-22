# Security policy

## Reporting a vulnerability

Please report security issues privately to **security@kgspin.pro**. Do not open a public
issue, pull request or discussion for a suspected vulnerability.

Include, where you can:
- the affected repository and the commit hash or tag;
- what the issue is and what an attacker could do with it;
- steps to reproduce, or a proof of concept;
- whether you believe it is already public.

What happens next:
1. We acknowledge your report.
2. We confirm or rule out the issue and tell you which.
3. If confirmed, we prepare a fix, agree a disclosure date with you, and credit you in the release notes unless you
   ask us not to.

Please give us a reasonable chance to fix the issue before you disclose it.

## Supported versions

kgspin-mcp is alpha. Security fixes are made on the latest commit of `main` only.

The server runs [kgspin-core](https://github.com/kgspin/kgspin-core) and the bundles of
[kgspin-blueprint](https://github.com/kgspin/kgspin-blueprint). An issue in either of those belongs to that
repository; report it to the same address, and its own `SECURITY.md` says which versions are supported.

## What the server is trusted to do

The server runs on your machine, started by your MCP host, and acts on what a chat asks of it. Its boundaries are
described in the README, "Safety model": it reads only inside the folders given with `--allow` (symlinks resolved
first, then the open file checked again by its descriptor; hard-linked files refused by default), writes only inside
its output folder (a private folder; links in it are never followed), makes no network call itself, reads
documents as text only, and never returns secret values. The output folder is not trusted: every file the server
reads back from it as its own (run records, graphs, check records, held proposals, provenance records) is signed
with a per-user key kept outside every allowed folder (`$XDG_STATE_HOME/kgspin-mcp/run-key`, else
`~/.local/state/kgspin-mcp/run-key`, or `--state-dir`), and an unsigned or changed one is refused; an existing output
folder without a marker signed with that key is refused unless it is empty. The engine's own output files are not
signed: the server reads them once, right after the engine process it started has ended. Anyone who can read the key,
or write in the output folder while a run is going, can still forge results: keep the key private. Text from a
document is returned labelled as untrusted data, with control characters and every Unicode format character
(category Cf, including bidirectional controls, zero-width and tag characters) replaced. Files in `--bundle-dir` and
`--flow-dir` folders are read only as bundles and pipelines, never as documents. A way to make it read or write
outside those folders, run document content, serve a file it did not write as its own, or reveal a secret is a
vulnerability: please report it.

Known limits, not vulnerabilities: synchronous tools block the server while they run (up to 60 s for a PDF, 10 s for
a bundle's patterns, about 25 s for `check_proposals` at its caps after a restart); the engine process has no time
budget of its own for its patterns; `quote_checked` does not check that a quote lies within one sentence or that two
different names are two different entities.

The chat assistant that calls the tools is not trusted with more than those folders: give `--allow` the narrowest
folder that holds the documents you want to extract.

## Trust boundary: model weights

kgspin-core **downloads model weights at run time from third-party endpoints** (Hugging Face and the spaCy model
releases) the first time a model is used, when you pass `--allow-model-download` (to `kgspin-quickstart` or to this
server). Those weights are not part of this repository and are not reviewed by this project. Loading a model runs
third-party files on your machine, so treat every model source as a trust boundary:

- download models only from sources you trust;
- in restricted environments, pre-download the weights, review them, and run without `--allow-model-download`;
- the models kgspin-core loads, with their source endpoints and licences, are listed in kgspin-core's `NOTICE`, and
  its `SECURITY.md` describes the known limitations of how they are fetched.

## Scope

In scope: the code and data in this repository on `main`. Out of scope: kgspin-core and kgspin-blueprint (see
"Supported versions"), MCP hosts, third-party models and data, and vulnerabilities in dependencies that are already
reported upstream (report those upstream; tell us if a version we use is affected).
