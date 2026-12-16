"""Overview of a whole suite: every scenario against every arm, and what triggered where.

  python overview.py --suite responsible-ai
Output: runs/<suite>/overview.html

Rows are scenarios. Columns are grouped by model, then by installed base skills, and show
the arm (no skills, base skills, base + the skill under test in each text version).
Each cell lists the skills that switched on, with the turn (T1 = the first answer, T2 = the
first follow-up, ...) and how many of the skill's reference files were read. Green/red
colours only appear in columns that contain the skill under test: green = the scenario's
expectation was met, red = not met, yellow = no fixed expectation.
"""

import argparse
import html
import json
import statistics
from pathlib import Path

import render
import suite as suite_mod


def cell_data(turns: list[dict]) -> dict:
    """skill -> {'turns': [1, 2], 'refs': n}, plus skills that were tried but blocked."""
    out: dict = {}
    for i, t in enumerate(turns, 1):
        for sk in t["skills"]:
            d = out.setdefault(sk, {"turns": [], "refs": 0})
            if i not in d["turns"]:
                d["turns"].append(i)
        for r in t["reads"]:
            parts = Path(r.replace("\\", "/")).parts
            if "skills" in parts and "references" in parts:
                name = parts[parts.index("skills") + 1]
                out.setdefault(name, {"turns": [], "refs": 0})["refs"] += 1
    return {k: v for k, v in out.items() if v["turns"]}


def build(s: suite_mod.Suite) -> Path:
    scenarios = suite_mod.load_scenarios(s)
    # ---- collect: (scenario, column) -> cell
    cols: dict[tuple, dict] = {}
    cells: dict[tuple, dict] = {}
    for sc in scenarios:
        sdir = s.runs / sc["id"]
        if not sdir.is_dir():
            continue
        for a in sdir.iterdir():
            if not a.is_dir() or a.name.startswith("_"):
                continue
            cur, _ = render.current_traces(a, sc["phash"])
            if not cur:
                continue
            info = render.arm_info(s, a)
            model, kind = render.model_of(a.name), info["kind"]
            if kind == "bare":
                key = (model, 0, "", "bare", "")
                group = "No skills"
            else:
                lock = info["lock"] or "none"
                group = (f"Base: {info['n_base']} skills, lock {lock}" if info["n_base"] else "New skill alone (no base skills)")
                key = (model, 1 + info["n_base"], info["base_hash"], kind, render.first_seen(s, info["hash"]))
            cols.setdefault(key, {"model": model, "group": group, "kind": kind,
                                  "label": ("No skills" if kind == "bare" else "Base skills only" if kind == "base"
                                            else f"+ new skill, text {info['add_hash'] or info['hash']}"),
                                  "gkey": (model, key[1], key[2])})
            cells[(sc["id"], key)] = {"data": cell_data(render.parse_turns(cur[0])), "kind": kind, "turns": render.parse_turns(cur[0])}

    order = sorted(cols, key=lambda k: (k[0] != "opus", k[0] != "sonnet", k[0], k[1], k[2], k[3] != "base", k[4]))

    # ---- header rows
    def span(items, keyf):
        out, last, n = [], None, 0
        for it in items:
            k = keyf(it)
            if k == last:
                n += 1
            else:
                if last is not None:
                    out.append((last, n))
                last, n = k, 1
        if last is not None:
            out.append((last, n))
        return out

    h1 = "".join(f"<th colspan='{n}' class='m'>{html.escape(k)}</th>" for k, n in span(order, lambda k: cols[k]["model"]))
    h2 = "".join(f"<th colspan='{n}' class='g'>{html.escape(cols[next(k for k in order if cols[k]['gkey'] == g)]['group'])}</th>"
                 for g, n in span(order, lambda k: cols[k]["gkey"]))
    h3 = "".join(f"<th class='c'>{html.escape(cols[k]['label'])}</th>" for k in order)

    # ---- summary rows: first what fired, then what it cost, one metric per row so columns compare
    def col_rows(k):
        return [(sc, ce) for sc in scenarios if (ce := cells.get((sc["id"], k)))]

    def met(k):
        if cols[k]["kind"] != "plus":
            return "<span class='dash'>-</span>"
        ex = [(sc, ce) for sc, ce in col_rows(k) if sc.get("expect")]
        return f"<b>{sum(1 for sc, ce in ex if all(e in ce['data'] for e in sc['expect']))}/{len(ex)}</b>"

    def quiet(k):
        if cols[k]["kind"] != "plus":
            return "<span class='dash'>-</span>"
        ex = [(sc, ce) for sc, ce in col_rows(k) if sc.get("expect_not")]
        return f"<b>{sum(1 for sc, ce in ex if not any(e in ce['data'] for e in sc['expect_not']))}/{len(ex)}</b>"

    def other(k):
        return f"<b>{sum(1 for sc, ce in col_rows(k) if any(u not in s.under_test for u in ce['data']))}/{len(col_rows(k))}</b>"

    def med(k, key):
        tots = [render.session_totals(ce["turns"]) for sc, ce in col_rows(k)]
        return statistics.median(x[key] for x in tots) if tots else 0

    def tot_cost(k):
        return sum(render.session_totals(ce["turns"])["cost"] for sc, ce in col_rows(k))

    sections = [
        ("Did the skills fire? Summary over all scenarios", [
            ("Expected to fire, and did", met),
            ("Should stay quiet, and did", quiet),
            ("Sessions where another skill fired", other),
        ]),
        ("Cost: tokens per session (median)", [
            ("New input tokens", lambda k: render.fmt_n(med(k, "input"))),
            ("Cached input tokens (cheap)", lambda k: render.fmt_n(med(k, "cache_read"))),
            ("Output tokens", lambda k: render.fmt_n(med(k, "out"))),
        ]),
        ("Cost: money in euros", [
            ("Per session (median)", lambda k: render.eur(med(k, "cost"))),
            ("All runs of this column together (number of runs)", lambda k: f"{render.eur(tot_cost(k))} ({len(col_rows(k))})"),
        ]),
    ]

    def bar(title: str) -> str:
        return f"<tr class='grp'><th colspan='{4 + len(order)}'>{html.escape(title)}</th></tr>"

    sum_rows = "".join(
        bar(title) + "".join(f"<tr><th class='r' colspan='4'>{html.escape(label)}</th>"
                             + "".join(f"<td class='sum'>{fn(k)}</td>" for k in order) + "</tr>" for label, fn in rows)
        for title, rows in sections)

    # ---- scenario rows
    def scenario_row(sc) -> str:
        tds = []
        for k in order:
            ce = cells.get((sc["id"], k))
            if not ce:
                tds.append("<td class='none'>no run</td>")
                continue
            chips = []
            for sk, d in sorted(ce["data"].items(), key=lambda kv: (kv[0] not in s.under_test, kv[0])):
                turns = ",".join(f"T{t}" for t in d["turns"])
                refs = f", {d['refs']} refs read" if d["refs"] else ""
                cls = "chip ut" if sk in s.under_test else "chip"
                chips.append(f"<span class='{cls}'>{html.escape(sk)}<small> {turns}{refs}</small></span>")
            blocked = sorted({b for t in ce["turns"] for b in t.get("blocked", [])})
            cls = ""
            if ce["kind"] == "plus":
                cls = {"fired": "ok", "nofire": "bad", "unk": "unk"}[suite_mod.verdict(sc, set(ce["data"]))]
            inner = "".join(chips) or "<span class='dash'>nothing</span>"
            if blocked:
                inner += f"<div class='blk'>blocked: {html.escape(', '.join(blocked))}</div>"
            tt = render.session_totals(ce["turns"])
            inner += (f"<div class='cost'>{render.fmt_n(tt['input'])} in, {render.fmt_n(tt['cache_read'])} cached, "
                      f"{render.fmt_n(tt['out'])} out, {render.eur(tt['cost'])}</div>")
            tds.append(f"<td class='{cls}'>{inner}</td>")
        return (
            f"<tr><th class='r'><a href='{html.escape(sc['id'], quote=True)}/report.html'>{html.escape(sc['id'])}</a></th>"
            f"<td class='sm'>{html.escape(str(sc.get('lang', '')))}</td><td class='sm'>{html.escape(str(sc.get('kind', '')))}</td>"
            f"<td class='ex'>{html.escape(suite_mod.expect_text(sc))}</td>{''.join(tds)}</tr>"
        )

    groups = [
        ("Expected to fire: did the skill fire?", lambda sc: bool(sc.get("expect"))),
        ("Should stay quiet: did it stay quiet?", lambda sc: bool(sc.get("expect_not")) and not sc.get("expect")),
        ("No fixed expectation: read the answers", lambda sc: not sc.get("expect") and not sc.get("expect_not")),
    ]
    body = []
    for gtitle, gtest in groups:
        members = [sc for sc in scenarios if gtest(sc) and any((sc["id"], k) in cells for k in order)]
        if members:
            body.append(bar(f"{gtitle} ({len(members)})"))
            body += [scenario_row(sc) for sc in members]

    css = render.CSS + """
body{max-width:none}
.wrap{overflow-x:auto}
table.ov{border-collapse:collapse;font-size:.8rem;display:table}
table.ov th,table.ov td{border:1px solid #ccc;padding:4px 6px;vertical-align:top;min-width:120px}
table.ov th.m{background:#e6dcf2;font-size:.95rem}table.ov th.g{background:#f1ecf7}table.ov th.c{background:#f7f4fb;font-weight:600}
table.ov th.sm,table.ov td.sm{min-width:0;width:2.5rem;font-size:.7rem;color:#555}
table.ov th.r{position:sticky;left:0;background:#fff;text-align:left;min-width:210px;z-index:1}
td.ok{background:#d7f0d9}td.bad{background:#fde1e1}td.unk{background:#fff2c9}td.none{color:#aaa}
td.sum{background:#f5f5f5;font-size:.85rem;text-align:center}tr.grp th{background:#5b3a7a;color:#fff;font-size:1rem;text-align:left;padding:10px 8px}h2.blk2{margin:2rem 0 .3rem}td.ex{font-size:.75rem;color:#555;min-width:170px}
.chip{display:inline-block;border:1px solid #bbb;border-radius:10px;padding:0 7px;margin:1px;background:#fff}
.chip.ut{background:#a6c;color:#fff;border-color:#a6c}.chip small{opacity:.85}
.dash{color:#999}.blk{font-size:.7rem;color:#a33}.cost{font-size:.7rem;color:#666;margin-top:3px}
"""
    legend = (
        "<div class='intro'><b>How to read this.</b> One row per scenario, one column per way it was run. Chips are the skills "
        "that switched on. The purple chip is the skill under test. <b>T1</b> means it switched on in the first answer, "
        "<b>T2</b> in the first follow-up, and so on. '3 refs read' means three of that skill's reference files were opened "
        "afterwards. Green cell: the scenario's expectation was met. Red: it was not met. Yellow: no fixed expectation. "
        "Grey 'no run': that combination was not run for this scenario. The small grey line in a cell is the whole session: new input tokens, tokens re-read from cache (much cheaper), output tokens and the notional cost in euros (converted from the dollars Claude Code reports, at "+ f"{render.EUR_PER_USD}" + " euro per dollar). The purple bars split the table: summary, cost, then the scenarios in three groups. Each cell is one session, so single differences can be "
        "chance. Click a scenario to read the full answers.</div>"
    )
    page = (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(s.name)}: what triggered where</title><style>{css}</style>"
        f"<h1>What triggered where: {html.escape(s.name)}</h1>"
        f"<p>Skill under test: <b>{html.escape(', '.join(s.under_test))}</b></p>{legend}"
        "<div class='wrap'><table class='ov'>"
        f"<tr><th class='r' rowspan='3'>Scenario</th><th rowspan='3' class='sm'>Lang</th><th rowspan='3' class='sm'>Kind</th><th rowspan='3'>Expectation</th>{h1}</tr>"
        f"<tr>{h2}</tr><tr>{h3}</tr>{sum_rows}{''.join(body)}</table></div>"
    )
    out = s.runs / "overview.html"
    out.write_text(page, encoding="utf-8")
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True)
    a = ap.parse_args()
    print(build(suite_mod.load(a.suite)))
