"""Loads the three trained model files once and exposes plain functions.

No torch, no scikit-learn: LightGBM text model + JSON calibrator, ONNX policy, JSON hedge model.
Feature definitions here MUST match the training notebooks (see documentation/MODEL_TRAINING.md).
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from app.config import settings


# ---------------------------------------------------------------- pair model (Cartel Lens)
@dataclass
class PairModel:
    booster: object
    features: list[str]
    cal_x: np.ndarray
    cal_y: np.ndarray
    metrics: dict

    def score(self, feats: dict[str, float]) -> dict:
        x = np.array([[feats[f] for f in self.features]], dtype=float)
        raw = float(self.booster.predict(x)[0])
        cal = float(np.interp(raw, self.cal_x, self.cal_y))
        contrib = self.booster.predict(x, pred_contrib=True)[0]       # SHAP values from LightGBM itself
        shap = {f: round(float(c), 4) for f, c in zip(self.features, contrib[:-1])}
        return {"raw": raw, "probability": cal, "shap": shap}


# ---------------------------------------------------------------- next_action policy
@dataclass
class Policy:
    session: object
    spec: dict
    metrics: dict

    @property
    def actions(self) -> list[str]:
        return self.spec["actions"]

    def obs_vector(self, state: dict) -> np.ndarray:
        v = [state[o["name"]] / o["scale"] for o in self.spec["obs"]]
        lo, hi = self.spec["clip"]
        return np.clip(np.array(v, dtype=np.float32), lo, hi)

    def rank(self, state: dict) -> list[dict]:
        obs = self.obs_vector(state)[None]
        logits = self.session.run(None, {"obs": obs})[0][0]
        p = np.exp(logits - logits.max()); p = p / p.sum()
        order = np.argsort(-p)
        return [{"action": self.actions[i], "probability": round(float(p[i]), 4),
                 "needs_human": self.actions[i] in self.spec["needs_human"]} for i in order]


def rule_based_action(state: dict) -> str:
    """Same rule baseline the PPO was compared against in notebook 02."""
    o = state
    slack = o["days_to_need"] - (o["days_to_promise"] + o["belief_slip"])
    if o["alt_ready"] > 0.5 and o["alt_lead_days"] < o["days_to_promise"] + o["belief_slip"] - 5:
        return "alt_quote_or_switch"
    if slack < -5 and o["criticality"] >= 0.9 and o["expedite_fee"] < 0.15:
        return "expedite"
    if slack < -3 and o["escalated"] < 0.5:
        return "escalate"
    if slack < 0 and o["followups_sent"] < 4 and o["days_since_reply"] >= 2:
        return "follow_up_firm"
    if o["days_since_reply"] >= 5:
        return "follow_up_polite"
    return "wait"


# ---------------------------------------------------------------- hedge model
@dataclass
class HedgeModel:
    spec: dict

    def __post_init__(self):
        self._date = re.compile(self.spec["date_regex"], re.I)
        self._num = re.compile(self.spec["long_number_regex"])

    @staticmethod
    def _count(text: str, cues: list[str]) -> int:
        t = " " + re.sub(r"[^a-z0-9' ]+", " ", text.lower()) + " "
        return sum(t.count(" " + c + " ") for c in cues)

    def features(self, text: str) -> list[float]:
        caps = self.spec["caps"]
        return [min(self._count(text, self.spec["hedge_cues"]), caps["hedge_cues"]),
                min(self._count(text, self.spec["firm_cues"]), caps["firm_cues"]),
                float(bool(self._date.search(text))), float(bool(self._num.search(text))),
                math.log1p(len(text.split()))]

    def score(self, text: str) -> dict:
        f = self.features(text)
        z = self.spec["intercept"] + float(np.dot(self.spec["coef"], f))
        hits = [c for c in self.spec["hedge_cues"] if self._count(text, [c])]
        firm = [c for c in self.spec["firm_cues"] if self._count(text, [c])]
        return {"hedge": round(1 / (1 + math.exp(-z)), 4), "hedge_words": hits, "commitment_words": firm,
                "has_date": bool(f[2]), "has_tracking_number": bool(f[3])}


# ---------------------------------------------------------------- loading
@dataclass
class Models:
    pair: PairModel | None
    policy: Policy | None
    hedge: HedgeModel | None
    status: dict


_models: Models | None = None


def _load_json(p: Path) -> dict:
    return json.loads(p.read_text(encoding="utf-8"))


def load(models_dir: Path | None = None) -> Models:
    global _models
    d = Path(models_dir or settings().models_dir)
    status: dict[str, str] = {}
    pair = policy = hedge = None
    try:
        import lightgbm as lgb
        cd = d / "cartel_lens"
        cal = _load_json(cd / "pair_calibrator.json")
        pair = PairModel(lgb.Booster(model_file=str(cd / "pair_model.txt")), _load_json(cd / "pair_features.json")["features"],
                         np.array(cal["x"]), np.array(cal["y"]), _load_json(cd / "pair_metrics.json"))
        status["pair_model"] = "ok"
    except Exception as e:  # keep the API up; skills will hand off to a human
        status["pair_model"] = f"missing: {e}"
    try:
        import onnxruntime as ort
        nd = d / "next_action"
        policy = Policy(ort.InferenceSession(str(nd / "next_action.onnx"), providers=["CPUExecutionProvider"]),
                        _load_json(nd / "next_action_spec.json"), _load_json(nd / "next_action_metrics.json"))
        status["next_action"] = "ok"
    except Exception as e:
        status["next_action"] = f"missing: {e}"
    try:
        hedge = HedgeModel(_load_json(d / "hedge" / "hedge_model.json"))
        status["hedge"] = "ok"
    except Exception as e:
        status["hedge"] = f"missing: {e}"
    _models = Models(pair, policy, hedge, status)
    _models.status.update(selftest(_models))
    return _models


def models() -> Models:
    return _models if _models is not None else load()


def selftest(m: Models) -> dict:
    """Reproduce values printed by the training notebooks. Mismatch => 'degraded' (skills then hand off)."""
    out = {}
    if m.hedge:
        exp = _load_json(Path(settings().models_dir) / "hedge" / "hedge_metrics.json")["demo_scores"]
        ok = all(abs(m.hedge.score(t)["hedge"] - v) < 0.002 for t, v in exp.items())
        out["hedge_selftest"] = "ok" if ok else "degraded"
    if m.policy:
        base = dict(days_to_need=20, days_to_promise=18, belief_slip=0, vendor_on_time_rate=0.8, days_since_reply=1,
                    followups_sent=0, escalated=0, alt_ready=0, alt_lead_days=0, expedite_fee=0.1, criticality=0.5,
                    last_reply_hedge=0.2)
        probe = m.policy.metrics.get("scenario_probe", {}).get("on_track", {})
        got = {r["action"]: r["probability"] for r in m.policy.rank(base)}
        ok = all(abs(got[a] - p) < 0.002 for a, p in probe.items())
        out["next_action_selftest"] = "ok" if ok else "degraded"
    return out
