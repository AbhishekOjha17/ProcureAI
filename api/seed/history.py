"""Synthetic delivery history (clearly labelled source='synthetic') for the demo vendors.

Used by tracker.lead_time. Deterministic: fixed numpy seed, so every seed run gives the same rows.
Vendor D is fine on accessories but late on most busduct orders (the vendors table says 0.88 overall,
which hides that).
"""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from app.jobs import clock

# vendor short -> item_kind -> (orders, how many were late, tail sigma, tail median days late)
PROFILE: dict[str, dict[str, tuple[int, int, float, float]]] = {
    "A": {"switchgear": (8, 1, 0.5, 4), "busduct": (5, 1, 0.5, 4), "panel": (6, 1, 0.5, 3), "accessory": (10, 2, 0.4, 3)},
    "B": {"switchgear": (8, 2, 0.6, 6), "busduct": (5, 2, 0.6, 7), "panel": (8, 3, 0.7, 7), "accessory": (9, 2, 0.5, 4)},
    "C": {"switchgear": (10, 3, 0.9, 6), "busduct": (4, 1, 0.9, 8), "panel": (6, 2, 0.9, 7), "accessory": (10, 3, 0.9, 4)},
    "D": {"switchgear": (6, 1, 0.6, 5), "busduct": (14, 9, 0.7, 10), "panel": (4, 0, 0.5, 4), "accessory": (12, 0, 0.5, 3)},
}
PROMISED = {"switchgear": (49, 77), "busduct": (56, 84), "panel": (42, 63), "accessory": (14, 35)}


async def seed_history(conn, org_id) -> int:
    """Insert synthetic delivery rows for the org's vendors A-D. Returns the number of rows inserted."""
    rng = np.random.default_rng(20240607)
    vendors = await conn.fetch("SELECT id, short FROM vendors WHERE org_id=$1", org_id)
    await conn.execute("DELETE FROM delivery_history WHERE vendor_id = ANY($1::uuid[]) AND source='synthetic'",
                       [v["id"] for v in vendors])
    today: date = clock.today()
    rows = []
    for v in sorted(vendors, key=lambda r: r["short"]):
        for kind, (n, n_late, sigma, median) in PROFILE.get(v["short"], {}).items():
            late_flags = np.array([True] * n_late + [False] * (n - n_late))
            rng.shuffle(late_flags)
            for late in late_flags:
                promised = int(rng.integers(PROMISED[kind][0], PROMISED[kind][1] + 1))
                if late:
                    slip = 1 + int(round(rng.lognormal(np.log(median), sigma)))      # long right tail
                else:
                    slip = -min(int(round(abs(rng.normal(0, 1.5)))), 4)               # on time or a bit early
                delivered = today - timedelta(days=int(rng.integers(5, 730)))        # last 24 months
                rows.append((v["id"], kind, promised, max(promised + slip, 1), delivered))
    await conn.executemany(
        "INSERT INTO delivery_history (vendor_id, item_kind, promised_days, actual_days, delivered_on, source) "
        "VALUES ($1,$2,$3,$4,$5,'synthetic')", rows)
    return len(rows)
