"""scripts/key_from_tsv.py: answer-key rows (tab-separated) to the key.json compare_to_key reads."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

from kgspin_mcp.keycheck import load_key

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "key_from_tsv.py"
spec = importlib.util.spec_from_file_location("key_from_tsv", SCRIPT)
kft = importlib.util.module_from_spec(spec)
spec.loader.exec_module(kft)

HEAD = "document\tquote\tsubject\tsubject_type\trelationship\tobject\tobject_type\tstatus\treason\tnotes\n"


def test_converts_both_lists_and_widens_quotes(tmp_path) -> None:
    docs = tmp_path / "documents"
    docs.mkdir()
    (docs / "d.txt").write_text("A headline\n\n3 May 2026. Acme Corp bought Beta Labs for cash. Gamma Inc denied "
                                "that it would sell its sensing division.\n", encoding="utf-8")
    tsv = tmp_path / "rows.tsv"
    tsv.write_text("# a comment\n" + HEAD
                   + "d.txt\tAcme Corp bought Beta Labs\tAcme Corp\tCOMPANY\tacquired\tBeta Labs\tCOMPANY\tasserted"
                     "\treader note\tx\n"
                   + "d.txt\tdenied that it would sell\tGamma Inc\tCOMPANY\tdivested\tsensing division\tCOMPANY"
                     "\tnot asserted\tdenied\t\n", encoding="utf-8")
    out = tmp_path / "key.json"
    assert kft.main([str(tsv), "--documents", str(docs), "-o", str(out)]) == 0
    facts = load_key(out.read_text(encoding="utf-8"))
    assert [f["status"] for f in facts] == ["asserted", "not_asserted"]
    assert facts[0]["sentence"] == "Acme Corp bought Beta Labs for cash." and "reason" not in facts[0]
    assert facts[1]["reason"] == "denied" and facts[1]["source_file"] == "d.txt"
    assert facts[1]["sentence"] == "Gamma Inc denied that it would sell its sensing division."


def test_refuses_a_not_asserted_row_without_reason(tmp_path) -> None:
    tsv = tmp_path / "rows.tsv"
    tsv.write_text(HEAD + "d.txt\tq\tA\t\tacquired\tB\t\tnot asserted\t\t\n", encoding="utf-8")
    out = tmp_path / "key.json"
    assert kft.main([str(tsv), "-o", str(out)]) == 1 and not out.exists()
    assert json.loads(json.dumps(kft.sentence_of("One. Two three. Four", "three"))) == "Two three."
