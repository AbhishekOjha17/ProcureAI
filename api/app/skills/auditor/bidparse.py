"""Turn a bid PDF into structured facts, deterministically (no LLM): line items, sentences, contact details, metadata.

The LLM is only used later to double-check lines this parser could not read.
"""
from __future__ import annotations

import io
import math
import re
from dataclasses import dataclass, field
from datetime import datetime

import pdfplumber
from pypdf import PdfReader

LINE_RE = re.compile(r"^(?P<code>[A-Z]{2}-\d{2})\s*\|\s*(?P<desc>.+?)\s*\|\s*(?P<qty>[\d.,]+)\s*\|\s*(?P<unit>[\w.]+)\s*\|\s*(?P<price>EXCLUDED|[\d,]+(?:\.\d+)?)\s*\|")
PHONE_RE = re.compile(r"\+?\d[\d\s-]{8,}\d")
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
WORD_RE = re.compile(r"[a-z]+")


@dataclass
class BidLine:
    code: str
    description: str
    kind: str              # equipment | labour
    qty: float
    unit: str
    unit_price: float | None
    page: int


@dataclass
class ParsedBid:
    lines: list[BidLine]
    sentences: list[tuple[int, str]]          # (page, sentence)
    phones: list[str]
    emails: list[str]
    author: str | None
    created: datetime | None
    producer: str | None
    total: float | None
    text: str
    unparsed_rows: list[str] = field(default_factory=list)


def _parse_pdf_date(s: str | None) -> datetime | None:
    if not s:
        return None
    m = re.match(r"D:(\d{14})([+-]\d{2})'?(\d{2})", s)
    if not m:
        return None
    from datetime import timedelta, timezone
    sign = 1 if m.group(2)[0] == "+" else -1
    tz = timezone(sign * timedelta(hours=int(m.group(2)[1:]), minutes=int(m.group(3))))
    return datetime.strptime(m.group(1), "%Y%m%d%H%M%S").replace(tzinfo=tz)


def parse(pdf_bytes: bytes) -> ParsedBid:
    meta = PdfReader(io.BytesIO(pdf_bytes)).metadata or {}
    lines: list[BidLine] = []
    sentences: list[tuple[int, str]] = []
    unparsed: list[str] = []
    pages_text = []
    total = None
    with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
        for pno, page in enumerate(pdf.pages, start=1):
            txt = page.extract_text() or ""
            pages_text.append(txt)
            for raw in txt.splitlines():
                row = raw.strip()
                m = LINE_RE.match(row)
                if m:
                    price = None if m["price"] == "EXCLUDED" else float(m["price"].replace(",", ""))
                    lines.append(BidLine(m["code"], m["desc"], "labour" if m["code"].startswith("LB") else "equipment",
                                         float(m["qty"].replace(",", "")), m["unit"], price, pno))
                elif re.match(r"^[A-Z]{2}-\d{2}\b", row):
                    unparsed.append(row)
                elif row.upper().startswith("TOTAL"):
                    nums = re.findall(r"[\d,]+\.\d+", row)
                    total = float(nums[-1].replace(",", "")) if nums else None
                elif len(row.split()) >= 6 and "|" not in row:
                    for s in re.split(r"(?<=[.!?])\s+", row):
                        if len(s.split()) >= 6:
                            sentences.append((pno, s.strip()))
    text = "\n".join(pages_text)
    return ParsedBid(lines, sentences, sorted(set(PHONE_RE.findall(text))), sorted(set(EMAIL_RE.findall(text))),
                     (meta.get("/Author") or None), _parse_pdf_date(meta.get("/CreationDate")), meta.get("/Producer"),
                     total, text, unparsed)


# ---------------------------------------------------------------- pair features (must match notebook 01)
def _norm_sentence(s: str) -> str:
    # keep digits: "10% advance, 80%" and "15% advance, 75%" are different sentences
    return " ".join(re.findall(r"[a-z0-9]+", s.lower()))


def _rfq_sentences(rfq_text: str) -> set[str]:
    return {_norm_sentence(s) for s in re.split(r"(?<=[.!?])\s+", rfq_text) if s.strip()}


def _vocab(texts: list[str]) -> set[str]:
    v: set[str] = set()
    for t in texts:
        v.update(WORD_RE.findall(t.lower()))
    return v


def misspellings(bid: ParsedBid, reference_vocab: set[str]) -> set[str]:
    """Words of 6+ letters not in the reference vocabulary but within 1-2 edits of a word that is.
    The reference is the RFQ text plus a small domain word list, so 'comissioning' -> 'commissioning'."""
    from rapidfuzz.distance import Levenshtein
    out = set()
    words = set(WORD_RE.findall(" ".join(s for _, s in bid.sentences).lower()))
    for w in words:
        if len(w) < 6 or w in reference_vocab:
            continue
        if any(abs(len(w) - len(r)) <= 2 and Levenshtein.distance(w, r, score_cutoff=2) <= 2 for r in reference_vocab if len(r) >= 6):
            out.add(w)
    return out


DOMAIN_WORDS = ("commissioning certified engineers warranty guarantee installation specification delivery "
                "excluded included payment advance against handover validity submission extended earlier whichever "
                "supply panels deputed period offer quoted separately request testing includes include including "
                "engineers months subject change").split()


def pair_features(a: ParsedBid, b: ParsedBid, rfq_text: str, others: list[ParsedBid]) -> tuple[dict, dict]:
    """Returns (features for the model, evidence for the UI)."""
    pa = {l.code: l for l in a.lines if l.kind == "labour" and l.unit_price}
    pb = {l.code: l for l in b.lines if l.kind == "labour" and l.unit_price}
    common = sorted(set(pa) & set(pb))
    ratios = [math.log(pb[c].unit_price / pa[c].unit_price) for c in common]
    if ratios:
        import statistics as st
        med = st.median(ratios)
        r_std = st.pstdev(ratios)
        r_mean = abs(sum(ratios) / len(ratios))
        same = sum(abs(r - med) < 0.005 for r in ratios) / len(ratios)
    else:
        med, r_std, r_mean, same = 0.0, 1.0, 1.0, 0.0

    from rapidfuzz import fuzz
    rfq = _rfq_sentences(rfq_text)
    sa = {_norm_sentence(s): (p, s) for p, s in a.sentences}
    sb = {_norm_sentence(s): (p, s) for p, s in b.sentences}
    other_sents = [_norm_sentence(s) for o in others for _, s in o.sentences]

    def common_elsewhere(k: str) -> bool:
        # boilerplate: the RFQ's own words, or a sentence that another bidder also used
        return k in rfq or any(fuzz.ratio(k, o) >= 90 for o in other_sents)

    shared_sent = []
    for ka in sa:
        match = ka if ka in sb else next((kb for kb in sb if fuzz.ratio(ka, kb) >= 90), None)
        if match is not None and not common_elsewhere(ka):
            shared_sent.append(ka)

    ref_vocab = _vocab([rfq_text, " ".join(DOMAIN_WORDS)])
    ma, mb = misspellings(a, ref_vocab), misspellings(b, ref_vocab)
    shared_miss = sorted(ma & mb)

    if a.created and b.created:
        minutes = abs((a.created - b.created).total_seconds()) / 60
    else:
        minutes = 14 * 24 * 60
    # default authors that PDF tools write for everyone prove nothing
    generic = {"", "anonymous", "unknown", "user", "admin", "administrator", "owner", "microsoft office user", "reportlab", "none"}
    same_author = bool(a.author and b.author and a.author.strip().lower() == b.author.strip().lower()
                       and a.author.strip().lower() not in generic)
    norm_phone = lambda p: re.sub(r"\D", "", p)[-10:]
    same_phone = bool({norm_phone(p) for p in a.phones} & {norm_phone(p) for p in b.phones})

    feats = {
        "ratio_log_std": r_std, "ratio_abs_mean": r_mean, "share_same_ratio": same,
        "shared_rare_phrases": float(len(set(shared_sent))), "shared_misspellings": float(len(shared_miss)),
        "same_author": float(same_author), "log_minutes_apart": math.log1p(minutes), "same_phone": float(same_phone),
        "n_labour_lines": float(len(common)),
    }
    evidence = {
        "price": {"lines_compared": len(common), "median_ratio": round(math.exp(med), 4),
                  "share_within_0_5pct": round(same, 3),
                  "examples": [{"code": c, "a": pa[c].unit_price, "b": pb[c].unit_price,
                                "ratio": round(pb[c].unit_price / pa[c].unit_price, 4), "page_a": pa[c].page, "page_b": pb[c].page}
                               for c in common[:6]]},
        "text": {"shared_sentences": [sa[k][1] if k in sa else k for k in sorted(set(shared_sent))][:5],
                 "shared_misspellings": shared_miss},
        "metadata": {"author_a": a.author, "author_b": b.author, "same_author": same_author,
                     "minutes_apart": round(minutes, 1), "producer_a": a.producer, "producer_b": b.producer},
        "contact": {"same_phone": same_phone},
    }
    signal_types = {
        "price_pattern": same >= 0.5 and len(common) >= 5,
        "shared_text": len(set(shared_sent)) >= 1 or len(shared_miss) >= 1,
        "document_metadata": same_author,
        "contact": same_phone,
    }
    evidence["signal_types_agreeing"] = [k for k, v in signal_types.items() if v]
    return feats, evidence


def tender_screens(totals: list[float]) -> dict | None:
    """Descriptive screens on bid totals. Shown as plain numbers; no model (see MODEL_TRAINING.md)."""
    p = sorted(t for t in totals if t and t > 0)
    n = len(p)
    if n < 3:
        return None
    import statistics as st
    mean = st.mean(p); sd = st.stdev(p)
    losing = p[1:]
    sdl = st.stdev(losing) if len(losing) > 1 else float("nan")
    return {"n_bids": n, "cv": round(sd / mean, 4), "spread": round(p[-1] / p[0], 4),
            "gap_two_lowest": round((p[1] - p[0]) / p[0], 4),
            "relative_distance": round((p[1] - p[0]) / sdl, 4) if sdl and sdl > 0 else None}
