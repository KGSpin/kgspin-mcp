from __future__ import annotations

from pathlib import Path

import pytest

from kgspin_mcp import assist as A
from kgspin_mcp import catalog as C
from kgspin_mcp.paths import PathPolicy

DOC = Path(__file__).resolve().parent.parent / "examples" / "documents" / "brindlewave-acquisition.txt"


@pytest.fixture(scope="module")
def bundle():
    import kgspin_blueprint as bp
    b = bp.example_bundle("financial")
    return C.Catalog(PathPolicy([b.parent], b.parent / ".o", readonly_roots=C.shipped_roots())).view(b)


def text() -> str:
    return DOC.read_text(encoding="utf-8")


def reasons(res: dict, bucket: str) -> list[str]:
    return [r["reason"] for r in res[bucket]["refused"]]


def test_schema_slice_numbers_sentences(bundle) -> None:
    s = A.schema_slice(bundle, Path("b.json"), DOC, text(), start_sentence=2, max_sentences=2)
    assert [x["n"] for x in s["sentences"]] == [2, 3]
    assert s["sentences"][0]["text"].startswith("Quillmoor Analytics will operate")
    assert s["next_start_sentence"] == 4
    assert {"acquired", "offers"} <= {r["relationship"] for r in s["relationships"]}
    assert s["mode"] == "assistant-proposed" and s["document"]["text_digest"].startswith("sha256:")


def test_accepts_a_supported_relationship(bundle) -> None:
    res, g = A.check(bundle, DOC, text(),
                     [{"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems announced"},
                      {"name": "Quillmoor Analytics", "type": "COMPANY", "quote": "acquired Quillmoor Analytics"}],
                     [{"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics",
                       "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"}])
    assert res["relationships"]["counts"] == {"quote_checked": 1, "refused": 0}
    assert g["kind"] == "assistant-proposed" and len(g["edges"]) == 1
    assert g["edges"][0]["span"]["char_start"] == 0


ENTS = [{"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems announced"},
        {"name": "Quillmoor Analytics", "type": "COMPANY", "quote": "acquired Quillmoor Analytics"},
        {"name": "Tarnfield Robotics", "type": "COMPANY", "quote": "competes with Tarnfield Robotics"},
        {"name": "Velloran Freight Software", "type": "COMPANY", "quote": "and Velloran Freight Software"},
        {"name": "Leeds", "type": "COMMERCIAL_OFFERING", "quote": "offices in Leeds"},
        {"name": "Harrowgate", "type": "COMMERCIAL_OFFERING", "quote": "the Harrowgate scheduling"}]


@pytest.mark.parametrize("rel,reason", [
    ({"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Tarnfield Robotics",
      "subject_type": "COMPANY", "object_type": "COMPANY",
      "quote": "Brindlewave Systems acquired Tarnfield Robotics"}, "quote_not_found"),
    ({"subject": "Brindlewave Systems", "relationship": "headquartered_in", "object": "Leeds",
      "quote": "offices in Leeds"}, "unknown_relationship"),
    ({"subject": "Brindlewave Systems", "relationship": "offers", "object": "Quillmoor Analytics",
      "quote": "acquired Quillmoor Analytics"}, "type_not_allowed"),
    ({"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Nobody Inc",
      "quote": "acquired Quillmoor Analytics"}, "endpoint_unknown"),
    ({"subject": "Quillmoor Analytics", "relationship": "offers", "object": "Leeds",
      "object_type": "COMMERCIAL_OFFERING", "quote": "keep its offices in Leeds"}, "name_not_in_quote"),
    ({"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics",
      "quote": ""}, "no_evidence_returned"),
    ({"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Velloran Freight Software",
      "object_type": "COMPANY", "quote": "Brindlewave Systems announced today"}, "surface_missing"),
    ({"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Brindlewave Systems",
      "quote": "Brindlewave Systems offers"}, "same_endpoint"),
    ({"subject": "Harrowgate", "relationship": "acquired", "object": "Quillmoor Analytics", "subject_type": "COMPANY",
      "quote": "Brindlewave Systems offers the Harrowgate"}, "type_conflict"),
])
def test_refusals(bundle, rel: dict, reason: str) -> None:
    res, g = A.check(bundle, DOC, text(), ENTS, [rel])
    assert reasons(res, "relationships") == [reason]
    assert g["edges"] == []


def test_entity_refusals(bundle) -> None:
    res, _ = A.check(bundle, DOC, text(), [
        {"name": "Leeds", "type": "CITY", "quote": "offices in Leeds"},
        {"name": "Quillmoor Analytics", "type": "COMPANY", "quote": "not in the text"},
        {"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems offers"},
        {"name": "Brindlewave Systems", "type": "COMPANY", "quote": "Brindlewave Systems offers"},
        {"name": "Harrowgate", "type": "COMMERCIAL_OFFERING", "quote": "Brindlewave Systems offers the"},
        {"name": "", "type": "COMPANY", "quote": "x"}], [])
    assert sorted(reasons(res, "entities")) == sorted(["unknown_type", "quote_not_found", "duplicate",
                                                       "name_not_in_quote", "missing_field"])
    assert res["entities"]["counts"]["quote_checked"] == 1


def test_undirected_relationship_either_order(bundle) -> None:
    rel = {"subject": "Tarnfield Robotics", "relationship": "competes_with", "object": "Brindlewave Systems",
           "subject_type": "COMPANY", "object_type": "COMPANY",
           "quote": "Brindlewave Systems competes with Tarnfield Robotics"}
    res, _ = A.check(bundle, DOC, text(), ENTS, [rel])
    assert res["relationships"]["counts"]["quote_checked"] == 1


def test_the_check_record_carries_the_texts_digest(bundle) -> None:
    res, _ = A.check(bundle, DOC, text(), [], [])
    assert res["text_digest"] == A.text_digest(text()) and "warning" not in res     # a warning is the reply's


# ------------------------------------------------------------------------- what a relationship's ends must be
WRONG = ("Beta Inc acquired Acme Corp in 2020. Acme Corp denied it would acquire Gamma LLC. "
         "Jane Smith founded Acme Corp.\n")
WRONG_ENTS = [{"name": "Acme Corp", "type": "PERSON", "quote": "Beta Inc acquired Acme Corp in 2020."},
              {"name": "Beta Inc", "type": "COMPANY", "quote": "Beta Inc acquired Acme Corp"},
              {"name": "Jane Smith", "type": "PERSON", "quote": "Jane Smith founded Acme Corp."}]


def _wrong(bundle, rels: list[dict], ents: list[dict] = WRONG_ENTS):
    return A.check(bundle, Path("d.txt"), WRONG, ents, rels)


def test_a_type_on_the_relationship_never_overrides_the_accepted_entity(bundle) -> None:
    res, g = _wrong(bundle, [{"subject": "Acme Corp", "relationship": "acquired", "object": "Beta Inc",
                              "subject_type": "COMPANY", "object_type": "COMPANY",
                              "quote": "Beta Inc acquired Acme Corp"}])
    assert reasons(res, "relationships") == ["type_conflict"] and g["edges"] == []


def test_both_ends_must_be_accepted_entities_and_the_edge_carries_their_ids(bundle) -> None:
    res, g = _wrong(bundle, [{"subject": "Acme Corp", "relationship": "acquired", "object": "Gamma LLC",
                              "subject_type": "COMPANY", "object_type": "COMPANY",
                              "quote": "Acme Corp denied it would acquire Gamma LLC"}])
    assert reasons(res, "relationships") == ["endpoint_unknown"]
    ents = [*WRONG_ENTS[1:], {"name": "Acme Corp", "type": "COMPANY", "quote": "Beta Inc acquired Acme Corp"}]
    res, g = _wrong(bundle, [{"subject": "Beta Inc", "relationship": "acquired", "object": "Acme Corp",
                              "quote": "Beta Inc acquired Acme Corp"}], ents)
    assert res["relationships"]["counts"]["quote_checked"] == 1
    ids = {e["name"]: e["id"] for e in g["entities"]}
    (edge,) = g["edges"]
    assert (edge["subject_id"], edge["object_id"]) == (ids["Beta Inc"], ids["Acme Corp"])
    assert all(e["subject_id"] and e["object_id"] for e in g["edges"])


def test_one_name_is_never_split_into_two_ends(bundle) -> None:
    ents = [{"name": n, "type": "COMPANY", "quote": "Beta Inc acquired Acme Corp"} for n in ("Acme Corp", "Acme")] + [
        {"name": "Corp", "type": "COMPANY", "quote": "Acme Corp"}]
    res, g = _wrong(bundle, [{"subject": "Acme", "relationship": "acquired", "object": "Corp", "quote": "Acme Corp"},
                             {"subject": "Acme", "relationship": "acquired", "object": "Acme Corp",
                              "quote": "acquired Acme Corp"}], ents)
    assert reasons(res, "relationships") == ["overlapping_endpoints", "overlapping_endpoints"] and g["edges"] == []


def test_a_self_loop_is_refused(bundle) -> None:
    res, _ = _wrong(bundle, [{"subject": "Beta Inc", "relationship": "acquired", "object": "beta  inc",
                              "quote": "Beta Inc acquired"}])
    assert reasons(res, "relationships") == ["same_endpoint"]


def test_direction_is_not_checked_and_the_answer_says_so(bundle) -> None:
    ents = [*WRONG_ENTS[1:], {"name": "Acme Corp", "type": "COMPANY", "quote": "Beta Inc acquired Acme Corp"}]
    res, _ = _wrong(bundle, [{"subject": "Acme Corp", "relationship": "acquired", "object": "Beta Inc",
                              "quote": "Beta Inc acquired Acme Corp"}], ents)
    assert res["relationships"]["counts"]["quote_checked"] == 1          # reversed, but the schema allows both orders
    assert "its direction (a reversed proposal passes" in res["quote_checked_means"]
    assert "direction" in res["relationships"]["quote_checked"][0]["not_checked"]
    # an order the schema's types make impossible is refused: holds_position_at joins a person to a company
    res, _ = _wrong(bundle, [{"subject": "Beta Inc", "relationship": "holds_position_at", "object": "Jane Smith",
                              "quote": "Jane Smith founded Acme Corp"}], ents)
    assert reasons(res, "relationships") == ["type_not_allowed"]


def test_the_order_proposals_arrive_in_does_not_change_the_graph(bundle) -> None:
    rels = [{"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics",
             "quote": "Brindlewave Systems announced today that it has acquired Quillmoor Analytics"},
            {"subject": "Brindlewave Systems", "relationship": "competes_with", "object": "Tarnfield Robotics",
             "quote": "Brindlewave Systems competes with Tarnfield Robotics"},
            {"subject": "Brindlewave Systems", "relationship": "acquired", "object": "Quillmoor Analytics",
             "quote": "Quillmoor Analytics will operate as a subsidiary of Brindlewave Systems"}]
    _, a = A.check(bundle, DOC, text(), ENTS, rels)
    _, b = A.check(bundle, DOC, text(), ENTS[::-1], rels[::-1])
    assert a["content_sha256"] == b["content_sha256"] and len(a["edges"]) == 2
