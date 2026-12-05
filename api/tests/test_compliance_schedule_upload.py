"""Compliance rules, critical path, and reading bids in other layouts."""
from pathlib import Path

from app.skills.auditor import bidparse
from app.skills.auditor.compliance import check_clause, parse_clauses
from app.skills.auditor.pdfextract import align_codes, from_tables, is_pdf
from app.skills.tracker.critical_items import cpm

DEMO = Path(__file__).resolve().parents[1] / "seed" / "demo"


def test_spec_clauses_and_planted_gaps():
    clauses = {c["id"]: c for c in parse_clauses((DEMO / "spec.pdf").read_bytes())}
    assert list(clauses) == ["3.1", "3.2", "3.3", "3.4", "3.5", "3.6", "3.7", "3.8"]
    bid = {v: bidparse.parse((DEMO / f"bid_{v}.pdf").read_bytes()) for v in "ABCD"}
    st = lambda cid, v: check_clause(clauses[cid], bid[v])["status"]  # noqa: E731
    assert st("3.4", "B") == "excluded"                      # B excludes LB-13 testing
    assert st("3.5", "B") == "does_not_comply" and st("3.5", "D") == "does_not_comply"   # 12-month warranty
    assert st("3.5", "A") == "complies"
    assert st("3.6", "D") == "does_not_comply"               # 11 weeks > 10
    assert all(st("3.3", v) == "not_stated" for v in "ABCD")  # nobody names IEC 61439


def test_critical_path():
    acts = [{"code": "A", "duration_days": 5, "depends_on": []}, {"code": "B", "duration_days": 10, "depends_on": ["A"]},
            {"code": "C", "duration_days": 3, "depends_on": ["A"]}, {"code": "D", "duration_days": 2, "depends_on": ["B", "C"]}]
    r = cpm(acts)
    assert r["end"] == 17 and r["critical_path"] == ["A", "B", "D"] and r["slack"]["C"] == 7


def test_table_bid_is_read_and_aligned():
    data = (Path(__file__).parent / "fixture_table_bid.pdf").read_bytes()
    assert is_pdf(data) and not is_pdf(b"hello")
    lines = from_tables(data)
    assert len(lines) == 5 and lines[3]["unit_price"] is None and lines[1]["unit_price"] == 21400
    ref = [{"code": l.code, "description": l.description} for l in bidparse.parse((DEMO / "bid_A.pdf").read_bytes()).lines]
    aligned = align_codes(lines, ref)
    assert sum(not l["code"].startswith(("L-",)) and not l["code"].isdigit() for l in aligned) >= 4
