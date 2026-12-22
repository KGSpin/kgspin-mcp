"""Turn answer-key rows kept in a spreadsheet (tab-separated) into the key.json that compare_to_key reads.

Columns, by header name (other columns are ignored; lines starting with "#" are comments):

    document  quote  subject  subject_type  relationship  object  object_type  status  reason

``status`` is ``asserted`` or ``not asserted`` (``not_asserted`` also accepted); a not-asserted row needs a
``reason``. ``document`` is the source file name. With ``--documents DIR`` each quote is widened to the whole
sentence of DIR/<document> that contains it (the sentence is shown on the report, and a not-asserted entry is
also matched by it); without it, or when the quote is not found, the quote itself is used.

    python scripts/key_from_tsv.py relationships.tsv [more.tsv ...] --documents documents/ -o key.json

The result is checked with the server's own key reader before it is written.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from pathlib import Path

from kgspin_mcp.keycheck import load_key

REQUIRED = ("document", "quote", "subject", "relationship", "object", "status")
END = re.compile(r"[.!?](?=\s|$)")


def sentence_of(text: str, quote: str) -> str | None:
    """The sentence of ``text`` that contains ``quote`` (runs of whitespace compared as one space). A line break also
    ends a sentence (titles and datelines have no full stop), unless the quote itself runs across lines."""
    for line in text.splitlines():
        found = _sentence(line, quote)
        if found:
            return found
    return _sentence(text, quote)


def _sentence(text: str, quote: str) -> str | None:
    flat = " ".join(text.split())
    q = " ".join(quote.split())
    at = flat.find(q)
    if at < 0:
        return None
    start = max((m.end() for m in END.finditer(flat, 0, at)), default=0)
    end = next((m.end() for m in END.finditer(flat, at + len(q))), len(flat))
    return flat[start:end].strip()


def rows(path: Path) -> list[dict]:
    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith("#")]
    reader = csv.DictReader(io.StringIO("\n".join(lines)), delimiter="\t", quoting=csv.QUOTE_NONE)
    missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
    if missing:
        raise SystemExit(f"{path}: missing column {missing[0]!r}; needed: {', '.join(REQUIRED)}")
    return list(reader)


def entry(row: dict, documents: Path | None) -> dict:
    status = row["status"].strip().replace(" ", "_")
    quote = row["quote"].strip()
    sentence = None
    if documents is not None and (documents / row["document"]).is_file():
        sentence = sentence_of((documents / row["document"]).read_text(encoding="utf-8"), quote)
    out = {"subject": row["subject"].strip(), "relationship": row["relationship"].strip(),
           "object": row["object"].strip()}
    if status != "asserted":
        out["status"] = status
        out["reason"] = (row.get("reason") or "").strip()
    out["source_file"] = row["document"].strip()
    out["sentence"] = sentence or quote
    for k in ("subject_type", "object_type"):
        if (row.get(k) or "").strip():
            out[k] = row[k].strip()
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("tsv", nargs="+", type=Path)
    ap.add_argument("--documents", type=Path, help="folder holding the documents named in the document column")
    ap.add_argument("-o", "--output", type=Path, required=True)
    a = ap.parse_args(argv)
    items = [entry(r, a.documents) for p in a.tsv for r in rows(p)]
    text = json.dumps(items, indent=1, ensure_ascii=False) + "\n"
    try:
        facts = load_key(text)
    except ValueError as exc:
        print(f"not written: {exc}", file=sys.stderr)
        return 1
    a.output.write_text(text, encoding="utf-8")
    n = sum(1 for f in facts if f["status"] == "not_asserted")
    print(f"{a.output}: {len(facts)} entries ({len(facts) - n} asserted, {n} not asserted)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
