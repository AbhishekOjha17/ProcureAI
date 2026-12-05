"""Spec fingerprint: pull the hard facts out of messy item text so two names for one item can be compared.

Hard facts (a clash on any of them means "not the same item"): amps, volts, kva, kvar, kw, poles,
material, type, standards.  Soft facts (quantities, can differ because of partial delivery): length_m, count.
"""
from __future__ import annotations

import re

HARD = ("amps", "volts", "kva", "kvar", "kw", "poles", "material", "type", "standards")

# main type word -> regex; the first one that matches in this order is the item's "type"
TYPES = [
    ("acb", r"\bacb\b|air\s*circuit\s*breaker"),
    ("mccb", r"\bmccb\b|moulded\s*case"),
    ("busduct", r"bus\s*-?\s*duct|busway|bus\s*trunking"),
    ("apfc", r"\bapfc\b|power\s*factor"),
    ("mat", r"\bmats?\b"),
    ("meter", r"\bmeter\b"),
    ("spd", r"\bspd\b|surge\s*protection"),
    ("cable", r"\bcables?\b"),
    ("panel", r"\bpanels?\b"),
]


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def fingerprint(text: str) -> dict:
    """Return only the facts found, e.g. {"amps": 2500, "material": "al", "type": "busduct", "length_m": 60.0}."""
    t = (text or "").lower().replace("×", "x")
    fp: dict = {}
    # voltage first so "1100V" is not read as anything else
    m = re.search(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(kv|v)\b", t)
    if m:
        fp["volts"] = _num(m.group(1)) * (1000 if m.group(2) == "kv" else 1)
    m = re.search(r"(?<![\w.])(\d{2,5})\s*(?:a|amp|amps|ampere|amperes)\b", t)
    if m:
        fp["amps"] = _num(m.group(1))
    for key, pat in (("kvar", r"kvar"), ("kva", r"kva"), ("kw", r"kw")):
        m = re.search(r"(?<![\w.])(\d+(?:\.\d+)?)\s*" + pat + r"\b", t)
        if m:
            fp[key] = _num(m.group(1))
    # poles: TPN / 3P+N / 4W mean 4 conductors, TP means 3
    if re.search(r"\btpn\b|3\s*p\s*\+\s*n|\b4\s*(?:p|pole|poles|w|wire)\b", t):
        fp["poles"] = 4
    elif re.search(r"\btp\b|\b3\s*(?:p|pole|poles|w|wire)\b", t):
        fp["poles"] = 3
    else:
        m = re.search(r"\b([12])\s*(?:p|pole|poles)\b", t)
        if m:
            fp["poles"] = int(m.group(1))
    al = re.search(r"\b(?:al|alu|aluminium|aluminum)\b", t)
    cu = re.search(r"\b(?:cu|copper)\b", t)
    if al and not cu:
        fp["material"] = "al"
    elif cu and not al:
        fp["material"] = "cu"
    m = re.search(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:m|mtr|mtrs|meter|meters|metre|metres)\b", t)
    if m:
        fp["length_m"] = _num(m.group(1))
    m = re.search(r"(?<![\w.])(\d+)\s*(?:nos?\.?|pcs?|pieces|units?)(?![a-z])", t)
    if m:
        fp["count"] = int(m.group(1))
    stds = sorted({f"{a.upper()} {n}" for a, n in re.findall(r"\b(iec|is|bs|en|ieee)\s*[-:]?\s*(\d{2,6})\b", t)})
    if stds:
        fp["standards"] = stds
    for name, pat in TYPES:
        if re.search(pat, t):
            fp["type"] = name
            break
    return fp


def compare(fa: dict, fb: dict) -> tuple[float, list[str], list[str]]:
    """Return (score 0..1, reasons for matching, conflicts).

    No shared hard fact -> score 0 (no evidence either way).  Any clash -> score at most 0.3.
    """
    matched, conflicts = [], []
    for k in HARD:
        if k not in fa or k not in fb:
            continue
        a, b = fa[k], fb[k]
        if k == "standards":
            if set(a) & set(b):
                matched.append("standard " + "/".join(sorted(set(a) & set(b))))
            else:
                conflicts.append(f"standard differs ({', '.join(a)} vs {', '.join(b)})")
            continue
        label = {"amps": "current", "volts": "voltage", "kva": "kVA", "kvar": "kVAr", "kw": "kW",
                 "poles": "poles", "material": "material", "type": "item type"}[k]
        sa, sb = _show(k, a), _show(k, b)
        if a == b:
            matched.append(f"{label} {sa}")
        else:
            conflicts.append(f"{label} differs ({sa} vs {sb})")
    if conflicts:
        return round(0.3 * len(matched) / (len(matched) + len(conflicts)), 2), matched, conflicts
    if not matched:
        return 0.0, [], []
    return min(1.0, 0.5 + 0.2 * len(matched)), matched, []


def _show(k: str, v) -> str:
    unit = {"amps": "A", "volts": "V", "kva": "kVA", "kvar": "kVAr", "kw": "kW"}.get(k)
    if unit:
        return f"{v:g}{unit}"
    if k == "poles":
        return f"{v}P"
    return {"al": "Al", "cu": "Cu"}.get(v, str(v))


# ---------------------------------------------------------------- text normalising for fuzzy matching
_SYN = [(r"bus\s*-?\s*duct", "busduct"), (r"\b(?:aluminum|alu|al)\b", "aluminium"), (r"\bcu\b", "copper"),
        (r"\b(?:mtrs?|metres?|meters?)\b", "m"), (r"\bw/", "with "), (r"\bnos?\.?(?![a-z])", "no"),
        (r"\btpn\b", "4p"), (r"\btp\b", "3p"), (r"\bengg\b\.?", "engineering"), (r"\bpvt\b|\bltd\b|\bllp\b|\bworks\b", " ")]


def normalise(text: str) -> str:
    t = (text or "").lower()
    for pat, rep in _SYN:
        t = re.sub(pat, rep, t)
    t = re.sub(r"(\d)\s+(a|v|kv|kva|kvar|kw|m|p)\b", r"\1\2", t)     # "2500 A" -> "2500a"
    t = re.sub(r"[^a-z0-9.+]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()
