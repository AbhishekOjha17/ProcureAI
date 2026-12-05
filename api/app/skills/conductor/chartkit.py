"""Chart rule-book for charts the agents draw in the sandbox.

The LLM-written script must draw ONLY through this kit (uploaded as cc_chart.py next to the data), so every chart
follows the same rules no matter what the model writes:
  - long or many category labels -> horizontal bars, sorted, never squeezed or rotated text
  - more than 12 categories -> top 11 + "Others"
  - money in Indian units (Rs L / Cr), never 1e6 offsets
  - one axis only; one colour for one series; a fixed colour order for several series (validated palette)
  - a legend only for 2+ series; selective value labels; hairline grid; no top/right frame
  - all-zero series are dropped and said so in the subtitle (so "labour = 0" can't hide a wrong dataset)
"""

CHARTKIT_SRC = r'''
import math
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.ticker import FuncFormatter, MaxNLocator
import textwrap

PALETTE = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]  # fixed order, CVD-validated
INK, MUTED, GRID, AXIS = "#111216", "#6b7280", "#e7e7e7", "#c2c2c2"
MONEY_WORDS = ("amount", "price", "inr", "value", "total", "cost", "rs")
plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 10, "axes.edgecolor": AXIS, "axes.labelcolor": MUTED,
                     "xtick.color": MUTED, "ytick.color": MUTED, "axes.titlesize": 13, "axes.titleweight": "bold"})
NOTES = []


def inr(x, _=None):
    a = abs(x)
    if a >= 1e7: return f"Rs {x/1e7:.2f} Cr"
    if a >= 1e5: return f"Rs {x/1e5:.1f} L"
    if a >= 1e3: return f"Rs {x/1e3:.0f}k"
    return f"Rs {x:.0f}"


def _num(x, _=None):
    a = abs(x)
    return f"{x/1e6:.1f}M" if a >= 1e6 else f"{x/1e3:.0f}k" if a >= 1e4 else f"{x:g}"


def _is_money(name):
    return any(w in (name or "").lower() for w in MONEY_WORDS)


def _fold(labels, series, top=11):
    if len(labels) <= top + 1:
        return labels, series
    order = sorted(range(len(labels)), key=lambda i: -sum(abs(s[i]) for s in series.values()))
    keep, rest = order[:top], order[top:]
    labels2 = [labels[i] for i in keep] + [f"Others ({len(rest)})"]
    series2 = {k: [v[i] for i in keep] + [sum(v[i] for i in rest)] for k, v in series.items()}
    NOTES.append(f"{len(rest)} smaller categories folded into Others")
    return labels2, series2


def _finish(ax, fig, title, subtitle, horizontal, money, path):
    fmt = FuncFormatter(inr if money else _num)
    axis = ax.xaxis if horizontal else ax.yaxis
    axis.set_major_locator(MaxNLocator(nbins=4 if horizontal else 5))     # few ticks: money labels are wide
    axis.set_major_formatter(fmt)
    lo, hi = (ax.get_xlim() if horizontal else ax.get_ylim())
    (ax.set_xlim if horizontal else ax.set_ylim)(lo, hi * 1.14)            # room for value labels
    ax.grid(axis="x" if horizontal else "y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for s in ("top", "right"):
        ax.spines[s].set_visible(False)
    ax.set_title(title, loc="left", color=INK, pad=18)
    sub = " · ".join([x for x in [subtitle] + NOTES if x])
    if sub:
        ax.text(0, 1.02, sub, transform=ax.transAxes, color=MUTED, fontsize=9)
    fig.tight_layout()
    fig.savefig(path, dpi=160)
    plt.close(fig)


def bar(labels, values=None, *, series=None, title="", subtitle="", value_name="value", stacked=False,
        path="/home/user/output/chart.png"):
    """bar(labels, values) for one series, or bar(labels, series={"Equipment": [...], "Labour": [...]}, stacked=True)."""
    labels = [str(l) for l in labels]
    series = dict(series) if series else {value_name: list(values)}
    series = {k: [float(x or 0) for x in v] for k, v in series.items()}
    for k in [k for k, v in series.items() if not any(v)]:
        NOTES.append(f"'{k}' is zero everywhere: check the data covers it"); series.pop(k)
    if not series:
        raise ValueError("nothing to plot: every series is zero")
    if len(series) == 1:   # one series: sort biggest first
        (k, v), = series.items()
        idx = sorted(range(len(labels)), key=lambda i: -v[i])
        labels, series = [labels[i] for i in idx], {k: [v[i] for i in idx]}
    labels, series = _fold(labels, series)
    horizontal = max(len(l) for l in labels) > 10 or len(labels) > 6
    n = len(labels)
    fig, ax = plt.subplots(figsize=(8.5, max(3.2, 0.42 * n + 1.4)) if horizontal else (8.5, 4.4))
    pos = list(range(n))[::-1] if horizontal else list(range(n))
    width = 0.62 / (1 if stacked or len(series) == 1 else len(series))
    base = [0.0] * n
    for i, (k, v) in enumerate(series.items()):
        off = 0 if stacked or len(series) == 1 else (i - (len(series) - 1) / 2) * width
        p = [x + off for x in pos]
        kw = dict(color=PALETTE[i % len(PALETTE)], edgecolor="white", linewidth=2 if stacked else 0, label=k)
        bars = ax.barh(p, v, height=width, left=base, **kw) if horizontal else ax.bar(p, v, width=width, bottom=base, **kw)
        if stacked:
            base = [b + x for b, x in zip(base, v)]
    if horizontal:
        ax.set_yticks(pos); ax.set_yticklabels([textwrap.fill(l, 30, max_lines=2, placeholder="…") for l in labels])
    else:
        ax.set_xticks(pos); ax.set_xticklabels(labels)
    money = _is_money(value_name) or any(_is_money(k) for k in series)
    if len(series) == 1 and n <= 12:   # selective direct labels: one series, few bars
        (k, v), = series.items()
        for x, val in zip(pos, v):
            t = inr(val) if money else _num(val)
            if horizontal: ax.text(val, x, "  " + t, va="center", color=INK, fontsize=9)
            else: ax.text(x, val, t, ha="center", va="bottom", color=INK, fontsize=9)
    if len(series) > 1:
        ax.legend(frameon=False, loc="lower right" if horizontal else "upper right", fontsize=9)
    _finish(ax, fig, title, subtitle, horizontal, money, path)


def line(x, series, *, title="", subtitle="", value_name="value", path="/home/user/output/chart.png"):
    """line(dates_or_labels, {"name": [...]}) — one axis only."""
    fig, ax = plt.subplots(figsize=(8.5, 4.2))
    for i, (k, v) in enumerate(series.items()):
        ax.plot(list(x), list(v), color=PALETTE[i % len(PALETTE)], linewidth=2, label=k, marker="o", markersize=4)
    if len(series) > 1:
        ax.legend(frameon=False, fontsize=9)
    fig.autofmt_xdate(rotation=0, ha="center")
    _finish(ax, fig, title, subtitle, False, _is_money(value_name) or any(_is_money(k) for k in series), path)
'''

RULES = """Charts: NEVER use matplotlib directly. Import the house chart kit and call it once:
    import sys; sys.path.insert(0, "/home/user/input"); import cc_chart
    cc_chart.bar(labels, values, title="...", subtitle="...", value_name="amount_inr")          # one series
    cc_chart.bar(labels, series={"Equipment": [...], "Labour": [...]}, stacked=True, title="...", value_name="amount_inr")
    cc_chart.line(dates, {"Promised": [...], "Need-by": [...]}, title="...")
The kit decides orientation, sorting, money formatting and colours. Pass full names as labels (it handles long text).
Title = the answer in a few words (e.g. "Desert Grid is 11 days late"), not the question."""


# words that tell which dataset a question needs; used to switch away from a dataset that cannot answer it
NEEDS = {
    "bid_lines": ("labour", "labor", "equipment", "line item", "line-item", "bidder", "bid ", "bids", "quoted", "quote",
                  "excluded", "spread", "rate", "unit price", "cheapest"),
    "purchase_orders": ("order", "po ", "promised", "need by", "need-by", "delivery", "late", "deadline", "criticality"),
    "vendor_messages": ("message", "email", "reply", "replies", "hedge", "wrote", "response"),
}


def pick_dataset(question: str, chosen: str) -> tuple[str, str | None]:
    """Keep the chosen dataset unless the question clearly needs another one. Returns (dataset, note)."""
    q = f" {question.lower()} "
    hits = {d: sum(w in q for w in words) for d, words in NEEDS.items()}
    best = max(hits, key=hits.get)
    if hits[best] and hits.get(chosen, 0) == 0 and best != chosen:
        names = {"bid_lines": "Bid lines", "purchase_orders": "Purchase orders", "vendor_messages": "Vendor messages"}
        return best, f"Switched to {names[best]}: {names[chosen]} has no data for this question"
    return chosen, None
