"""Parse Mermaid text without an LLM: flowchart/graph, sequenceDiagram, erDiagram and gantt.

Output is a plain graph (nodes, edges, subgraphs) plus networkx checks. A gantt also becomes schedule rows
(code, name, duration_days, depends_on) with a critical path.
"""
from __future__ import annotations

import math
import re
from datetime import date, datetime, timedelta

import networkx as nx

KINDS = ("flowchart", "graph", "sequencediagram", "gantt", "erdiagram")


def detect(text: str) -> str | None:
    """Return the diagram type if the text starts like Mermaid, else None."""
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("%%") or s == "---":
            continue
        word = re.split(r"[\s;]", s, maxsplit=1)[0].lower()
        return {"flowchart": "flowchart", "graph": "flowchart", "sequencediagram": "sequence",
                "gantt": "gantt", "erdiagram": "er"}.get(word)
    return None


def _clean(text: str) -> list[str]:
    out = []
    for line in text.replace("\r", "").splitlines():
        if line.strip().startswith("%%"):
            continue
        out.append(re.sub(r"\s+%%.*$", "", line).rstrip())
    return out


def _label(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] == '"':
        s = s[1:-1]
    return re.sub(r"<br\s*/?>", " ", s).strip()


# ------------------------------------------------------------------ flowchart
_SHAPES = [("([", "])", "stadium"), ("[(", ")]", "database"), ("[[", "]]", "subroutine"), ("((", "))", "circle"),
           ("{{", "}}", "hexagon"), ("[", "]", "box"), ("(", ")", "round"), ("{", "}", "decision"), (">", "]", "flag")]
_OP = re.compile(
    r"\s*(?:(?P<a>--|==)\s+(?P<t1>[^>|]*?[^->=|\s])\s+(?P<b>-->|==>|---|===)"
    r"|(?P<op><?(?:-{2,}|={2,}|-\.+-)>?)(?:\|(?P<t2>[^|]*)\|)?)\s*")


def _read_node(s: str, i: int):
    """Read 'id' or 'id[label]' at position i. Returns (id, label|None, shape|None, new_i) or None."""
    m = re.compile(r"[A-Za-z_]\w*").match(s, i)
    if not m:
        return None
    nid, j = m.group(0), m.end()
    for op, cl, shape in _SHAPES:
        if s.startswith(op, j):
            k = j + len(op)
            if k < len(s) and s[k] == '"':
                e = s.find('"', k + 1)
                if e == -1:
                    return None
                label, k2 = s[k + 1:e], e + 1
                end = s.find(cl, k2)
            else:
                end = s.find(cl, k)
                label, k2 = (s[k:end] if end != -1 else ""), k
            if end == -1:
                return None
            return nid, _label(label), shape, end + len(cl)
    return nid, None, None, j


def _parse_flow(lines: list[str]) -> dict:
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    subs: list[dict] = []
    stack: list[dict] = []
    warnings: list[str] = []
    direction = "TD"

    def touch(nid, label, shape):
        n = nodes.setdefault(nid, {"id": nid, "label": nid, "shape": "box", "subgraph": None})
        if label:
            n["label"], n["shape"] = label, shape or n["shape"]
        if stack and n["subgraph"] is None:
            n["subgraph"] = stack[-1]["id"]
            stack[-1]["nodes"].append(nid)
        return nid

    for raw in lines[1:] if lines else []:
        head = lines[0].split()
        if len(head) > 1:
            direction = head[1].rstrip(";")
        for stmt in [p for p in re.split(r";\s*(?=(?:[A-Za-z_]|$))", raw.strip()) if p.strip()]:
            s = stmt.strip().rstrip(";")
            low = s.lower()
            if not s or low.startswith(("classdef", "class ", "style ", "linkstyle", "click ", "direction", "%%")):
                continue
            if low.startswith("subgraph"):
                rest = s[8:].strip()
                m = re.match(r"([\w-]+)\s*(?:\[(.*)\])?$", rest)
                sid, title = (m.group(1), _label(m.group(2) or m.group(1))) if m else (rest, rest)
                sg = {"id": sid, "title": title, "nodes": [], "parent": stack[-1]["id"] if stack else None}
                subs.append(sg)
                stack.append(sg)
                continue
            if low == "end":
                if stack:
                    stack.pop()
                continue
            # a statement: group (op group)*, a group is node (& node)*
            i, prev, ok = 0, None, True
            while i < len(s):
                group = []
                while True:
                    r = _read_node(s, i)
                    if r is None:
                        ok = False
                        break
                    nid, label, shape, i = r
                    group.append(touch(nid, label, shape))
                    m = re.compile(r"\s*&\s*").match(s, i)
                    if m:
                        i = m.end()
                        continue
                    break
                if not ok:
                    break
                for a in prev or []:
                    for b in group:
                        edges.append({"src": a, "dst": b, "label": pending})
                m = _OP.match(s, i)
                if not m:
                    break
                pending = _label(m.group("t1") or m.group("t2") or "")
                i = m.end()
                prev = group
            if not ok:
                warnings.append(f"could not read line: {s[:60]}")
    return {"type": "flowchart", "direction": direction, "nodes": list(nodes.values()), "edges": edges,
            "subgraphs": subs, "warnings": warnings}


# ------------------------------------------------------------------ sequence / ER
def _parse_sequence(lines: list[str]) -> dict:
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    for s in (x.strip() for x in lines[1:]):
        m = re.match(r"(?:participant|actor)\s+(\w+)(?:\s+as\s+(.+))?$", s)
        if m:
            nodes.setdefault(m.group(1), {"id": m.group(1), "label": _label(m.group(2) or m.group(1)), "shape": "participant", "subgraph": None})
            continue
        m = re.match(r"(\w+)\s*(--?>>?|--?x|--?\)|-->|->)\s*[+-]?(\w+)\s*:\s*(.*)$", s)
        if m:
            for n in (m.group(1), m.group(3)):
                nodes.setdefault(n, {"id": n, "label": n, "shape": "participant", "subgraph": None})
            edges.append({"src": m.group(1), "dst": m.group(3), "label": m.group(4).strip(), "order": len(edges) + 1})
    return {"type": "sequence", "nodes": list(nodes.values()), "edges": edges, "subgraphs": [], "warnings": []}


def _parse_er(lines: list[str]) -> dict:
    nodes: dict[str, dict] = {}
    edges: list[dict] = []
    for s in (x.strip() for x in lines[1:]):
        m = re.match(r"(\w+)\s+([|}o][|o]?--[|o]?[|{o])\s+(\w+)\s*:\s*(.*)$", s)
        if m:
            for n in (m.group(1), m.group(3)):
                nodes.setdefault(n, {"id": n, "label": n, "shape": "entity", "subgraph": None})
            edges.append({"src": m.group(1), "dst": m.group(3), "label": _label(m.group(4)), "cardinality": m.group(2)})
    return {"type": "er", "nodes": list(nodes.values()), "edges": edges, "subgraphs": [], "warnings": []}


# ------------------------------------------------------------------ gantt
_DUR = re.compile(r"^(\d+(?:\.\d+)?)\s*([dwhms]|ms)$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_TAGS = {"crit", "done", "active", "milestone"}


def _days(tok: str) -> int | None:
    m = _DUR.match(tok.strip())
    if not m:
        return None
    n, unit = float(m.group(1)), m.group(2)
    per_day = {"d": 1, "w": 7, "h": 1 / 24, "m": 1 / 1440, "s": 1 / 86400, "ms": 1e-8}[unit]
    return max(1, math.ceil(n * per_day))


def _parse_gantt(lines: list[str]) -> dict:
    title, section, warnings = "", "", []
    tasks: list[dict] = []
    for s in (x.strip() for x in lines[1:]):
        if not s:
            continue
        low = s.lower()
        if low.startswith("title"):
            title = s[5:].strip()
            continue
        if low.startswith("section"):
            section = s[7:].strip()
            continue
        if low.startswith(("dateformat", "axisformat", "excludes", "includes", "todaymarker", "tickinterval", "weekday", "click", "accTitle".lower(), "accdescr")):
            continue
        if ":" not in s:
            continue
        name, meta = s.split(":", 1)
        toks = [t.strip() for t in meta.split(",") if t.strip()]
        tags = [t for t in toks if t.lower() in _TAGS]
        toks = [t for t in toks if t.lower() not in _TAGS]
        tid = None
        if toks and not (_DATE.match(toks[0]) or _DUR.match(toks[0]) or toks[0].lower().startswith("after ")) and re.match(r"^[\w-]+$", toks[0]):
            tid = toks.pop(0)
        start, end = None, None
        if len(toks) >= 2:
            start, end = toks[0], toks[1]
        elif len(toks) == 1:
            end = toks[0]
        t = {"name": name.strip(), "id": tid, "section": section, "tags": tags, "after": [], "start": None, "dur": None}
        if start and start.lower().startswith("after "):
            t["after"] = start[6:].split()
        elif start and _DATE.match(start):
            t["start"] = datetime.strptime(start, "%Y-%m-%d").date()
        elif start is None and tasks:
            t["after"] = [tasks[-1]["_ref"]]       # no start given: runs after the previous task
        if end:
            d = _days(end)
            if d is not None:
                t["dur"] = d
            elif _DATE.match(end) and t["start"]:
                t["dur"] = max(1, (datetime.strptime(end, "%Y-%m-%d").date() - t["start"]).days)
            elif _DATE.match(end):
                t["end_date"] = datetime.strptime(end, "%Y-%m-%d").date()
        t["_ref"] = tid or f"task{len(tasks) + 1}"
        tasks.append(t)
    rows = []
    code_of = {}
    for i, t in enumerate(tasks, 1):
        code_of[t["_ref"].lower()] = t["_ref"].upper() if t["id"] else f"T{i}"
    for t in tasks:
        if t["dur"] is None:
            t["dur"] = 1
            warnings.append(f"no readable duration for '{t['name']}': assumed 1 day")
        deps = []
        for a in t["after"]:
            if a.lower() in code_of:
                deps.append(code_of[a.lower()])
            else:
                warnings.append(f"'{t['name']}' starts after unknown task '{a}'")
        row = {"code": code_of[t["_ref"].lower()], "name": t["name"], "duration_days": t["dur"], "depends_on": deps}
        if t["start"]:
            row["start_date"] = t["start"].isoformat()
        if t["section"]:
            row["section"] = t["section"]
        rows.append(row)
    # tasks with a fixed start date and nothing before them: keep as roots; CPM measures from day 0
    nodes = [{"id": r["code"], "label": r["name"], "shape": "task", "subgraph": r.get("section") or None} for r in rows]
    edges = [{"src": d, "dst": r["code"], "label": ""} for r in rows for d in r["depends_on"]]
    return {"type": "gantt", "title": title, "nodes": nodes, "edges": edges, "subgraphs": [], "warnings": warnings,
            "schedule_rows": rows}


# ------------------------------------------------------------------ critical path
def critical_path(rows: list[dict]) -> dict:
    """CPM over rows {code, duration_days, depends_on}. Returns {ok, end, critical_path, slack} or {ok: False, error}."""
    g = nx.DiGraph()
    for r in rows:
        g.add_node(r["code"], dur=int(r["duration_days"]))
    for r in rows:
        for d in r["depends_on"]:
            if d in g:
                g.add_edge(d, r["code"])
    if not nx.is_directed_acyclic_graph(g):
        return {"ok": False, "error": "schedule has a loop", "end": None, "critical_path": [], "slack": {}}
    order = list(nx.topological_sort(g))
    es, ef = {}, {}
    for n in order:
        es[n] = max((ef[p] for p in g.predecessors(n)), default=0)
        ef[n] = es[n] + g.nodes[n]["dur"]
    end = max(ef.values(), default=0)
    ls = {}
    for n in reversed(order):
        lf = min((ls[s] for s in g.successors(n)), default=end)
        ls[n] = lf - g.nodes[n]["dur"]
    slack = {n: ls[n] - es[n] for n in order}
    return {"ok": True, "end": end, "critical_path": [n for n in order if slack[n] == 0], "slack": slack,
            "early_start": es, "early_finish": ef}


# ------------------------------------------------------------------ graph checks
def graph_checks(parsed: dict) -> list[dict]:
    """networkx checks: cycles, unreachable nodes, start/end nodes, longest path."""
    g = nx.DiGraph()
    for n in parsed["nodes"]:
        g.add_node(n["id"])
    for e in parsed["edges"]:
        g.add_edge(e["src"], e["dst"])
    if g.number_of_nodes() == 0:
        return [{"name": "empty", "ok": False, "detail": "no nodes found"}]
    checks = []
    cycles = []
    for c in nx.simple_cycles(g):
        cycles.append(c)
        if len(cycles) >= 5:
            break
    checks.append({"name": "cycles", "ok": not cycles,
                   "detail": "no cycles" if not cycles else "cycle: " + " -> ".join(cycles[0] + [cycles[0][0]]), "cycles": cycles})
    starts = [n for n in g if g.in_degree(n) == 0]
    ends = [n for n in g if g.out_degree(n) == 0]
    checks.append({"name": "start_nodes", "ok": bool(starts), "detail": starts or "none (everything is in a loop)"})
    checks.append({"name": "end_nodes", "ok": bool(ends), "detail": ends or "none"})
    if starts:
        seen = set()
        for s in starts:
            seen |= {s} | nx.descendants(g, s)
        lost = [n for n in g if n not in seen]
    else:
        lost = []
    isolated = [n for n in g if g.degree(n) == 0]
    checks.append({"name": "unreachable", "ok": not lost and not isolated,
                   "detail": "all nodes reachable" if not (lost or isolated) else f"unreachable or unconnected: {sorted(set(lost) | set(isolated))}"})
    if nx.is_directed_acyclic_graph(g) and g.number_of_edges():
        path = nx.dag_longest_path(g)
        checks.append({"name": "longest_path", "ok": True, "detail": path, "length": len(path)})
    return checks


def parse(text: str) -> dict:
    """Parse Mermaid text. Returns the graph dict with 'checks' (and schedule info for gantt). Raises ValueError if not Mermaid."""
    kind = detect(text)
    if kind is None:
        raise ValueError("not Mermaid text")
    lines = [l for l in _clean(text) if l.strip()]
    while lines and lines[0].strip() in ("---",):
        lines.pop(0)
    parsed = {"flowchart": _parse_flow, "sequence": _parse_sequence, "er": _parse_er, "gantt": _parse_gantt}[kind](lines)
    if kind == "gantt":
        cp = critical_path(parsed["schedule_rows"])
        parsed["critical_path"] = cp
        parsed["checks"] = [{"name": "cycles", "ok": cp["ok"], "detail": "no cycles" if cp["ok"] else cp["error"]}]
        if cp["ok"]:
            parsed["checks"].append({"name": "critical_path", "ok": True,
                                     "detail": f"{' -> '.join(cp['critical_path'])} = {cp['end']} days"})
    elif kind == "sequence":
        parsed["checks"] = [{"name": "messages", "ok": bool(parsed["edges"]), "detail": f"{len(parsed['edges'])} messages"}]
    else:
        parsed["checks"] = graph_checks(parsed)
    return parsed
