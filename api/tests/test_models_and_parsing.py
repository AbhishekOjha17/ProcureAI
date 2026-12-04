"""Fast checks that need no database: model files load and reproduce training outputs; the demo PDFs parse;
Cartel Lens flags exactly the planted pair."""
import itertools
import json
from pathlib import Path

import pytest

from app.models import runtime
from app.skills.auditor import bidparse

DEMO = Path(__file__).resolve().parent.parent / "seed" / "demo"


@pytest.fixture(scope="module")
def m():
    return runtime.load()


def test_models_load_and_selftest(m):
    assert m.status["pair_model"] == "ok"
    assert m.status["next_action"] == "ok"
    assert m.status["hedge"] == "ok"
    assert m.status["hedge_selftest"] == "ok"
    assert m.status["next_action_selftest"] == "ok"


def test_hedge_scores(m):
    assert m.hedge.score("We are working on it and will try our best to update soon.")["hedge"] > 0.9
    assert m.hedge.score("Confirmed, ships 12 Dec, tracking to follow.")["hedge"] < 0.1


def test_only_planted_pair_is_flagged(m):
    t = json.loads((DEMO / "tender.json").read_text(encoding="utf-8"))
    bids = {v: bidparse.parse((DEMO / f"bid_{v}.pdf").read_bytes()) for v in "ABCD"}
    assert all(len(b.lines) == 38 for b in bids.values())
    flagged = []
    for x, y in itertools.combinations("ABCD", 2):
        others = [bids[v] for v in "ABCD" if v not in (x, y)]
        f, ev = bidparse.pair_features(bids[x], bids[y], t["rfq_text"], others)
        p = m.pair.score(f)["probability"]
        if p >= 0.5 and len(ev["signal_types_agreeing"]) >= 2:
            flagged.append(x + y)
    assert flagged == ["AC"]


def test_policy_ranks_all_actions(m):
    st = dict(days_to_need=6, days_to_promise=9, belief_slip=8, vendor_on_time_rate=0.8, days_since_reply=1,
              followups_sent=0, escalated=1, alt_ready=0, alt_lead_days=0, expedite_fee=0.04, criticality=1.0,
              last_reply_hedge=0.2)
    ranked = m.policy.rank(st)
    assert len(ranked) == 7 and abs(sum(r["probability"] for r in ranked) - 1) < 1e-3
    assert runtime.rule_based_action(st) == "expedite"
