"""Turn the raw traces of a suite into readable HTML pages (for people who do not read JSON).

Layout under runs/<suite>/:
  index.html                                     overview: every scenario x every arm
  _versions/<hash>/                              exact skill text + meta for each skill set tested
  <scenario-id>/
      report.html                                the scenario: per model, arms side by side
      bare__<model>/                             no skills
      base-<hash>__<model>/                      the base skills only
      plus-<hash>__<model>/                      base skills + the added skills
        <n>_<prompt hash>_<stamp>.jsonl

  python render.py --suite responsible-ai
"""

import argparse
import html
import json
import os
import re
from pathlib import Path

import suite as suite_mod

# Claude Code reports cost in USD. Pages show euros, converted at this rate (override: SKILLBENCH_EUR_PER_USD).
DEFAULT_EUR_PER_USD = 0.92
try:
    EUR_PER_USD = float(os.environ.get("SKILLBENCH_EUR_PER_USD", DEFAULT_EUR_PER_USD))
except ValueError:
    EUR_PER_USD = DEFAULT_EUR_PER_USD

# Models are listed in this order on the pages; any other model comes after, alphabetically.
MODEL_ORDER = ("opus", "sonnet")


def model_rank(m: str) -> tuple:
    return (MODEL_ORDER.index(m) if m in MODEL_ORDER else len(MODEL_ORDER), m)


def eur(usd: float) -> str:
    return f"\u20ac{usd * EUR_PER_USD:.2f}"


SKILL_TEXT_MODES = ["all", "under-test", "names"]
SKILL_TEXT_HELP = ("what the reports show of skill text: all = everything (default), under-test = full text only for "
                   "the skills being tested, names = skill names only, no descriptions, text or reference files")

KIND_ORDER = {"bare": 0, "base": 1, "plus": 2}


def kind_of(arm_dir: str) -> str:
    return arm_dir.split("-", 1)[0].split("__", 1)[0]


def model_of(arm_dir: str) -> str:
    return arm_dir.partition("__")[2]


def hash_of(arm_dir: str) -> str:
    head = arm_dir.partition("__")[0]
    return head.split("-", 1)[1] if "-" in head else ""


# ---- tiny markdown to html (headings, bold, italic, code, lists, tables, paragraphs) ----

def _inline(s: str) -> str:
    s = html.escape(s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"(?<![*\w])\*([^*\n]+)\*(?![*\w])", r"<em>\1</em>", s)
    return s


def md(text: str) -> str:
    out, lines, i = [], text.split("\n"), 0
    while i < len(lines):
        ln = lines[i]
        if ln.strip().startswith("|") and i + 1 < len(lines) and re.match(r"^\s*\|[\s:|-]+\|\s*$", lines[i + 1]):
            head = [c.strip() for c in ln.strip().strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            t = "<table><tr>" + "".join(f"<th>{_inline(c)}</th>" for c in head) + "</tr>"
            t += "".join("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in r) + "</tr>" for r in rows)
            out.append(t + "</table>")
            continue
        if ln.strip().startswith("```"):
            i += 1
            code = []
            while i < len(lines) and not lines[i].strip().startswith("```"):
                code.append(lines[i])
                i += 1
            i += 1
            out.append("<pre>" + html.escape("\n".join(code)) + "</pre>")
            continue
        m = re.match(r"^(#{1,4})\s+(.*)", ln)
        if m:
            lvl = min(len(m.group(1)) + 2, 6)
            out.append(f"<h{lvl}>{_inline(m.group(2))}</h{lvl}>")
            i += 1
            continue
        if re.match(r"^\s*([-*]|\d+\.)\s+", ln):
            ordered = bool(re.match(r"^\s*\d+\.", ln))
            items = []
            while i < len(lines) and re.match(r"^\s*([-*]|\d+\.)\s+", lines[i]):
                items.append(re.sub(r"^\s*([-*]|\d+\.)\s+", "", lines[i]))
                i += 1
            tag = "ol" if ordered else "ul"
            out.append(f"<{tag}>" + "".join(f"<li>{_inline(x)}</li>" for x in items) + f"</{tag}>")
            continue
        if ln.strip():
            para = [ln]
            i += 1
            while i < len(lines) and lines[i].strip() and not re.match(r"^(#{1,4}\s|\s*([-*]|\d+\.)\s|\s*\||\s*```)", lines[i]):
                para.append(lines[i])
                i += 1
            out.append("<p>" + _inline(" ".join(para)) + "</p>")
            continue
        i += 1
    return "\n".join(out)


# ---- trace parsing ----

def parse_turns(path: Path) -> list[dict]:
    turns, cur = [], None
    pending = {}  # tool_use id -> (turn, skill name)
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue  # a half-written line must not break the whole report
        if e.get("type") == "bench_turn":
            cur = {"user": e["user"], "skills": [], "reads": [], "answer": "", "cost": 0.0,
                   "tokens": {"fresh": 0, "cache_write": 0, "cache_read": 0, "out": 0}, "ms": 0, "steps": 0}
            turns.append(cur)
        elif cur is None:
            continue
        elif e.get("type") == "system" and e.get("subtype") == "init":
            cur["model"] = e.get("model", "")
        elif e.get("type") == "assistant":
            for b in (e.get("message") or {}).get("content") or []:
                if b.get("type") == "text":
                    cur["last_text"] = b.get("text") or ""
                if b.get("type") != "tool_use":
                    continue
                inp = b.get("input") or {}
                if b.get("name") == "Skill":
                    name = inp.get("skill") or inp.get("name") or "?"
                    cur["skills"].append(name)
                    pending[b.get("id")] = (cur, name)
                elif b.get("name") == "Read":
                    cur["reads"].append(inp.get("file_path", ""))
        elif e.get("type") == "user":
            c = (e.get("message") or {}).get("content")
            for b in c if isinstance(c, list) else []:
                if b.get("type") == "tool_result" and b.get("tool_use_id") in pending:
                    turn, name = pending[b["tool_use_id"]]
                    if b.get("is_error") and "blocked" in str(b.get("content")):
                        if name in turn["skills"]:
                            turn["skills"].remove(name)
                        turn.setdefault("blocked", []).append(name)
        elif e.get("type") == "result":
            cur["answer"] = e.get("result") or cur.get("last_text", "")
            cur["cost"] += e.get("total_cost_usd") or 0.0
            u = e.get("usage") or {}
            tk = cur["tokens"]
            tk["fresh"] += u.get("input_tokens") or 0
            tk["cache_write"] += u.get("cache_creation_input_tokens") or 0
            tk["cache_read"] += u.get("cache_read_input_tokens") or 0
            tk["out"] += u.get("output_tokens") or 0
            cur["ms"] += e.get("duration_ms") or 0
            cur["steps"] += e.get("num_turns") or 0
            if e.get("is_error"):
                cur["error"] = e.get("subtype") or "error"
        elif e.get("type") == "harness_error":
            cur["answer"] = "[run failed] " + str(e.get("stderr", ""))
            cur["error"] = "harness_error"
    return turns


def fmt_n(n: float) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(int(n))


def session_totals(turns: list[dict]) -> dict:
    """Tokens, cost and time of one whole session (all turns together)."""
    tot = {"fresh": 0, "cache_write": 0, "cache_read": 0, "out": 0}
    for t in turns:
        for k in tot:
            tot[k] += t["tokens"][k]
    tot["cost"] = sum(t["cost"] for t in turns)
    tot["sec"] = sum(t["ms"] for t in turns) / 1000
    tot["steps"] = sum(t["steps"] for t in turns)
    tot["input"] = tot["fresh"] + tot["cache_write"]  # text the model had to read for the first time
    return tot


def short_read(p: str) -> str:
    parts = Path(p.replace("\\", "/")).parts
    return "/".join(parts[parts.index("skills") + 1:]) if "skills" in parts else Path(p).name


def stats(answer: str) -> dict:
    lines = answer.split("\n")
    return {
        "questions": len(re.findall(r"\?", answer)),
        "table_rows": max(0, len([l for l in lines if l.strip().startswith("|")]) - 2) if "|---" in answer else 0,
        "bullets": len(re.findall(r"^\s*([-*]|\d+\.)\s", answer, re.M)),
        "words": len(answer.split()),
    }


def fired_set(turns: list[dict]) -> set:
    return {x for t in turns for x in t["skills"]}


def arm_label(arm_dir: str) -> str:
    k, h = kind_of(arm_dir), hash_of(arm_dir)
    return {"bare": "No skills", "base": f"Base skills ({h})", "plus": f"Base + added skills ({h})"}.get(k, arm_dir)


def current_traces(arm: Path, phash: str) -> tuple[list[Path], list[Path]]:
    """Traces for the current prompt version, and traces made with an older prompt."""
    cur, old = [], []
    for t in sorted(arm.glob("*.jsonl")):
        parts = t.stem.split("_")
        (cur if len(parts) >= 3 and parts[1] == phash else old).append(t)
    return cur, old


CSS = """
body{font:15px/1.5 system-ui,Segoe UI,sans-serif;max-width:1900px;margin:2rem auto;padding:0 1rem;color:#1a1a1a}
h1{font-size:1.5rem}.intro{background:#f4f4f4;padding:1rem 1.2rem;border-radius:6px}
.meta{color:#555;font-size:.85rem;margin:.5rem 0}
.tag{display:inline-block;padding:1px 8px;border-radius:10px;font-size:.78rem;margin-right:4px;background:#e8e8e8}
.fired{background:#d7f0d9}.nofire{background:#fde1e1}.unk{background:#fff2c9}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(340px,1fr));gap:1rem;align-items:start}
.col{border:1px solid #d6d6d6;border-radius:8px;padding:0 1rem 1rem;min-width:0}
.col>h2{font-size:1rem;margin:.8rem 0 .3rem}
.model{font-size:1.2rem;margin:2rem 0 .5rem;border-bottom:2px solid #a6c;padding-bottom:.2rem}
.rowtitle{font-size:1rem;margin:1.5rem 0 .3rem;padding:.3rem .6rem;background:#f1ecf7;border-radius:6px}
.shift{background:#eef3fb;border-radius:6px;padding:.5rem .8rem;margin:.5rem 0;font-size:.9rem}
.dev{background:#e8f1fb;border-radius:8px;padding:.6rem 1rem;margin:.8rem 0;white-space:pre-wrap}
.ev{font-size:.85rem;color:#444;margin:.4rem 0}.ev code{background:#eee;padding:0 3px}
.ans{border-left:4px solid #a6c;padding:.2rem 1rem;margin:.6rem 0;background:#fcfaff;overflow-wrap:anywhere}
table{border-collapse:collapse;margin:.6rem 0;font-size:.85rem;display:block;overflow-x:auto;max-width:100%}
td,th{border:1px solid #ccc;padding:4px 8px;vertical-align:top}th{background:#f0f0f0}
.stats{font-size:.8rem;color:#666}
.tabs{margin:1rem 0;border-bottom:2px solid #ddd}.tabs button{border:0;background:none;padding:.5rem 1rem;font-size:1rem;cursor:pointer}.tabs .on{border-bottom:3px solid #a6c;font-weight:600}
details{margin:.4rem 0}summary{cursor:pointer}pre{background:#f4f4f4;padding:.5rem;overflow-x:auto;white-space:pre-wrap;font-size:.8rem}
.skillgrp{border:1px solid #ddd;border-radius:6px;padding:.3rem .8rem}
.idx td{font-size:.85rem}
@media(max-width:600px){body{margin:.5rem auto;font-size:14px}.cols{grid-template-columns:1fr}}
"""

JS = """<script>function tab(id,b){for(const x of document.querySelectorAll('.pane'))x.style.display=x.id===id?'block':'none';
for(const x of document.querySelectorAll('.tabs button'))x.classList.remove('on');b.classList.add('on')}</script>"""


# ---- skill text tab ----

def skills_tab(s: suite_mod.Suite, hashes: list[str], skill_text: str = "all") -> str:
    """skill_text: all = every installed skill; under-test = full text only for the skills under test; none = no text."""
    parts = []
    for h in hashes:
        vdir = s.runs / "_versions" / h
        snap = vdir / "skills-snapshot"
        if not snap.is_dir():
            parts.append(f"<p>No snapshot kept for version <code>{h}</code>.</p>")
            continue
        meta = json.loads((vdir / "meta.json").read_text(encoding="utf-8")) if (vdir / "meta.json").exists() else {}
        g = meta.get("git") or {}
        head = (
            f"<p>Version fingerprint <code>{html.escape(h)}</code>: a hash of the skill files in this set, because the "
            f"skill text itself is not versioned. First tested {html.escape(str(meta.get('first_seen', '?')))}."
            + (f" Repo at commit <code>{html.escape(g.get('commit', ''))}</code>, {g.get('uncommitted_files', '?')} uncommitted files." if g else "")
            + "</p>"
        )

        def file_block(path: Path, opened: bool) -> str:
            text = path.read_text(encoding="utf-8")
            front = ""
            m = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.S)
            if m:
                front = f"<pre>{html.escape(m.group(1))}</pre>"
                text = text[m.end():]
            rel = path.relative_to(snap).as_posix()
            return f"<details{' open' if opened else ''}><summary><code>{html.escape(rel)}</code></summary>{front}{md(text)}</details>"

        names = sorted((d.name for d in snap.iterdir() if d.is_dir()), key=lambda n: (n not in s.under_test, n))
        inner = [head]
        for n in names:
            files = sorted((snap / n).rglob("*.md"), key=lambda f: (f.name != "SKILL.md", f.as_posix()))
            focus = n in s.under_test
            if skill_text == "names" or (skill_text == "under-test" and not focus):
                body = "<p class='meta'>Content left out of this copy of the report (descriptions, text and reference files).</p>"
            else:
                body = "".join(file_block(f, focus and f.name == "SKILL.md") for f in files)
            label = f"{n} (under test)" if focus else n
            inner.append(f"<details class='skillgrp'{' open' if focus else ''}><summary><b>{html.escape(label)}</b></summary>{body}</details>")
        parts.append(f"<details open><summary><h2 style='display:inline'>Skill set {html.escape(h)}</h2></summary>{''.join(inner)}</details>")
    return "".join(parts)


# ---- one scenario ----

def run_card(trace: Path, skill_text: str = "all") -> str:
    turns = parse_turns(trace)
    tt = session_totals(turns)
    body = [f"<div class='meta'>run {html.escape(trace.stem.split('_', 2)[-1])}<br>"
            f"Whole session: {fmt_n(tt['input'])} new input tokens, {fmt_n(tt['cache_read'])} re-read from cache, "
            f"{fmt_n(tt['out'])} output tokens, {tt['steps']} steps, {tt['sec']:.0f} s, "
            f"{eur(tt['cost'])} (notional, API-equivalent)</div>"]
    for n, t in enumerate(turns, 1):
        body.append(f'<div class="dev"><b>Developer{" (follow-up " + str(n - 1) + ")" if n > 1 else ""}:</b>\n{html.escape(t["user"])}</div>')
        if t.get("blocked"):
            body.append('<div class="ev">Tried to use, but blocked in this test (not part of the set): ' + ", ".join(f"<code>{html.escape(x)}</code>" for x in t["blocked"]) + "</div>")
        if t["skills"]:
            body.append('<div class="ev">Skill switched on: ' + ", ".join(f"<code>{html.escape(x)}</code>" for x in t["skills"]) + "</div>")
        else:
            body.append('<div class="ev">No skill switched on in this turn.</div>')
        if t["reads"] and skill_text == "names":
            body.append(f'<div class="ev">{len(t["reads"])} reference file(s) read (names left out of this copy)</div>')
        elif t["reads"]:
            body.append('<div class="ev">Reference files it read: ' + ", ".join(f"<code>{html.escape(short_read(r))}</code>" for r in t["reads"]) + "</div>")
        if t.get("error"):
            body.append(f'<div class="ev"><b>This turn ended with an error ({html.escape(t["error"])}); the text may be cut off.</b></div>')
        st = stats(t["answer"])
        body.append(f'<div class="ans">{md(t["answer"])}</div>')
        body.append(f'<div class="stats">Answer shape: {st["words"]} words, {st["questions"]} question marks, {st["table_rows"]} table rows, {st["bullets"]} list items</div>')
    return "\n".join(body)


def shift_note(s: suite_mod.Suite, base_fired: set | None, plus_fired: set | None, version: str = "") -> str:
    """What changed in firing when the added skills joined the base skills."""
    if base_fired is None or plus_fired is None:
        return ""
    add = set(s.add)
    lost = sorted((base_fired - plus_fired) - add)
    gained = sorted((plus_fired - base_fired) - add)
    bits = [
        "Base skills alone fired: " + (", ".join(sorted(base_fired)) or "none"),
        f"With the added skills{' (version ' + version + ')' if version else ''}: " + (", ".join(sorted(plus_fired)) or "none"),
    ]
    if lost:
        bits.append("<b>Dropped after adding: " + html.escape(", ".join(lost)) + "</b>")
    if gained:
        bits.append("Newly fired besides the added skills: " + ", ".join(gained))
    return "<div class='shift'>" + "<br>".join(b if b.startswith("<b>") else html.escape(b) for b in bits) + "</div>"


def first_seen(s: suite_mod.Suite, h: str) -> str:
    f = s.runs / "_versions" / h / "meta.json"
    return json.loads(f.read_text(encoding="utf-8")).get("first_seen", "") if f.is_file() else ""


def arm_info(s: suite_mod.Suite, arm: Path) -> dict:
    """What an arm contained: kind, its own hash, the hash of its base part, lock used."""
    kind, h = kind_of(arm.name), hash_of(arm.name)
    info = {"kind": kind, "hash": h, "base_hash": "", "lock": None, "names": [], "n_base": 0}
    meta_f = arm / "arm.json"
    if meta_f.is_file():
        m = json.loads(meta_f.read_text(encoding="utf-8"))
        info["lock"] = m.get("lock")
        info["names"] = [n for n in m.get("skills", []) if n not in m.get("added", [])]
    vmeta = s.runs / "_versions" / h / "meta.json"
    snap = s.runs / "_versions" / h / "skills-snapshot"
    if kind in ("base", "plus") and vmeta.is_file():
        names = [n for n in json.loads(vmeta.read_text(encoding="utf-8")).get("skills", []) if n not in s.add]
        info["names"] = info["names"] or names
        if kind == "base":
            info["base_hash"] = h
        elif all((snap / n).is_dir() for n in names) and names:
            info["base_hash"] = suite_mod.skills_hash({n: snap / n for n in names})
    info["n_base"] = len(info["names"])
    info["add_hash"] = ""
    if kind == "plus" and snap.is_dir() and all((snap / n).is_dir() for n in s.add):
        info["add_hash"] = suite_mod.skills_hash({n: snap / n for n in s.add})
    return info


def arm_column(s: suite_mod.Suite, sc: dict, a: Path, repeat: bool = False, label: str | None = None, skill_text: str = "all"):
    """One column: (html, fired set of the current prompt or None)."""
    cur, old = current_traces(a, sc["phash"])
    kind = kind_of(a.name)
    tag, fired = "", None
    if cur:
        fired = fired_set(parse_turns(cur[0]))
        on = ", ".join(sorted(fired)) or "nothing"
        if kind == "plus":
            v = suite_mod.verdict(sc, fired)
            exp = []
            for e in sc.get("expect", []):
                exp.append(f"{e}: {'fired' if e in fired else 'DID NOT fire'}")
            for e in sc.get("expect_not", []):
                exp.append(f"{e} (should stay quiet): {'FIRED' if e in fired else 'stayed quiet'}")
            tag = (f'<span class="tag {v}">{html.escape("; ".join(exp)) or "no fixed expectation"}</span>'
                   f'<span class="tag">switched on in this session: {html.escape(on)}</span>')
        elif kind == "bare":
            tag = '<span class="tag">no skills available</span>'
        else:
            tag = f'<span class="tag">switched on in this session: {html.escape(on)}</span>'
    extra = "".join(f"<details><summary>run {i}</summary>{run_card(t, skill_text)}</details>" for i, t in enumerate(cur[1:], 2))
    older = (f"<details><summary>{len(old)} run(s) with an older version of this prompt</summary>"
             + "".join(run_card(t, skill_text) for t in old) + "</details>") if old else ""
    main = run_card(cur[0], skill_text) if cur else "<p>No run yet for the current prompt.</p>"
    label = label or arm_label(a.name)
    if repeat:
        tag += '<span class="tag">same run as in the row above, repeated for comparison</span>'
    return f'<div class="col"><h2>{html.escape(label)}</h2>{tag}{main}{extra}{older}</div>', fired


def render_scenario(s: suite_mod.Suite, sc: dict, skill_text: str = "all", out_dir: Path | None = None) -> Path:
    sdir = s.runs / sc["id"]
    arms = [d for d in sdir.iterdir() if d.is_dir() and not d.name.startswith("_")]
    by_model: dict[str, list[Path]] = {}
    for a in arms:
        by_model.setdefault(model_of(a.name), []).append(a)
    sections, hashes = [], set()
    for m in sorted(by_model, key=model_rank):
        infos = {a: arm_info(s, a) for a in by_model[m]}
        for i in infos.values():
            if i["hash"]:
                hashes.add(i["hash"])
        bares = [a for a, i in infos.items() if i["kind"] == "bare"]
        bases = {i["base_hash"]: a for a, i in infos.items() if i["kind"] == "base"}
        plus = sorted((a for a, i in infos.items() if i["kind"] == "plus"),
                      key=lambda a: (infos[a]["n_base"], infos[a]["base_hash"], first_seen(s, infos[a]["hash"])))
        # one row per base set: no skills | base | the added skill in each version tested
        plus_by_base: dict[str, list[Path]] = {}
        for a in plus:
            plus_by_base.setdefault(infos[a]["base_hash"], []).append(a)
        order = sorted(set(bases) | set(plus_by_base), key=lambda bh: (
            next((infos[a]["n_base"] for a in ([bases[bh]] if bh in bases else []) + plus_by_base.get(bh, [])), 0), bh))
        row_html, seen = [], set()  # row_html: (base hash, html)
        for bh in order:
            row = bares + ([bases[bh]] if bh in bases else []) + plus_by_base.get(bh, [])
            cols, firsts = [], {}
            for a in row:
                col, fired = arm_column(s, sc, a, repeat=a in seen, label=(f"Base + added skill, text {infos[a]['add_hash']}" if infos[a]["add_hash"] else None), skill_text=skill_text)
                seen.add(a)
                cols.append(col)
                if fired is not None:
                    firsts[a] = fired
            ref = next((infos[a] for a in row if infos[a]["kind"] in ("plus", "base")), None)
            title = "Row"
            if ref:
                lock = ref["lock"] or "none"
                vers = ", ".join(infos[a]["add_hash"] or infos[a]["hash"] for a in plus_by_base.get(bh, []))
                lock_names = set()
                if ref["lock"] and (suite_mod.LOCKS / ref["lock"]).is_file():
                    lock_names = set(json.loads((suite_mod.LOCKS / ref["lock"]).read_text(encoding="utf-8")).get("skills", {}))
                extra = [n for n in ref["names"] if lock_names and n not in lock_names]
                if ref["lock"] and not extra:
                    title = f"Base skills installed: {ref['n_base']} skills from lock file {html.escape(ref['lock'])}"
                elif ref["lock"]:
                    title = (f"Base skills installed: {len(lock_names)} from lock file {html.escape(ref['lock'])} + "
                             f"{len(extra)} more from the suite's earlier built-in list ({ref['n_base']} in total)")
                else:
                    title = f"Base skills installed: {ref['n_base']} skills from the suite's earlier built-in list (no lock file)"
                names = ", ".join(ref["names"])
                title += f"<details style='display:inline-block;margin-left:.6rem;font-weight:400'><summary>which skills</summary><small>{html.escape(names)}</small></details>"
            notes = "".join(
                shift_note(s, firsts.get(bases[bh]), firsts[a], infos[a]["add_hash"] or infos[a]["hash"])
                for a in plus_by_base.get(bh, []) if bh in bases and bases[bh] in firsts and a in firsts)
            row_html.append((bh, f"<h3 class='rowtitle'>{title}</h3>{notes}<div class='cols'>{''.join(cols)}</div>"))
        # the main row: base skills straight from a lock file (nothing extra), the most recently tested.
        # Every other setup (earlier built-in lists, the skill alone, ...) goes into a closed section below.
        def lock_only(bh: str) -> bool:
            arm = bases.get(bh)
            if arm is None or not infos[arm]["lock"]:
                return False
            lf = suite_mod.LOCKS / infos[arm]["lock"]
            return lf.is_file() and set(infos[arm]["names"]) <= set(json.loads(lf.read_text(encoding="utf-8")).get("skills", {}))
        cand = [bh for bh, _ in row_html if lock_only(bh)]
        main_bh = max(cand, key=lambda bh: first_seen(s, infos[bases[bh]]["hash"])) if cand else (row_html[-1][0] if row_html else None)
        main = "".join(h for bh, h in row_html if bh == main_bh)
        others = [h for bh, h in row_html if bh != main_bh]
        more = (f"<details><summary><b>Other setups tested ({len(others)})</b>: earlier built-in skill lists, the skill alone, ...</summary>"
                + "".join(others) + "</details>") if others else ""
        sections.append(f"<section><h2 class='model'>Model: {html.escape(m)}</h2>{main}{more}</section>")
    intro = (
        '<div class="intro"><b>What you are looking at.</b> The same developer message, sent to an AI coding assistant '
        "with different sets of skills installed: none, the base skills (what a project already has), and the base skills "
        "plus the skill under test. Each row is one comparison; the base column repeats in rows that share it. The tab "
        "'Skill text' shows the exact text used. Tag colours: green = the skill behaviour the test expected, red = not, "
        "yellow = no fixed expectation, judge it yourself. The tests only measure the skills themselves, not a project's "
        "own instruction files.<br><br><b>Questions worth asking while reading:</b> "
        + html.escape(s.cfg.get("reading_questions") or "Did the skill fire when it should, and stay quiet when it should not? "
                      "What did it do with the turn? Did adding it take attention away from an existing skill?")
        + "</div>"
    )
    head = (
        f"<h1>{html.escape(sc['id'])}</h1><div class='meta'>"
        f"<span class='tag'>{html.escape(str(sc.get('lang', '')))}</span><span class='tag'>{html.escape(str(sc.get('kind', '')))}</span>"
        f"<span class='tag'>{html.escape(suite_mod.expect_text(sc))}</span><br>"
        f"{html.escape(str(sc.get('notes', '')).strip())}</div>"
    )
    page = (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(sc['id'])}</title><style>{CSS}</style>{head}"
        "<div class='tabs'><button class='on' onclick=\"tab('c',this)\">Compare</button>"
        "<button onclick=\"tab('k',this)\">Skill text</button></div>"
        f"<div id='c' class='pane'>{intro}{''.join(sections)}</div>"
        f"<div id='k' class='pane' style='display:none'>{skills_tab(s, sorted(hashes), skill_text)}</div>{JS}"
    )
    out = (out_dir or sdir) / "report.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    return out


# ---- overview ----

def render_index(s: suite_mod.Suite) -> Path:
    scenarios = suite_mod.load_scenarios(s)
    arm_names = sorted({d.name for sc in scenarios if (s.runs / sc["id"]).is_dir()
                        for d in (s.runs / sc["id"]).iterdir() if d.is_dir() and not d.name.startswith("_")},
                       key=lambda n: (model_rank(model_of(n)), KIND_ORDER.get(kind_of(n), 9), n))
    rows, shifts = [], {}
    for sc in scenarios:
        sdir = s.runs / sc["id"]
        if not sdir.is_dir():
            continue
        cells, per_model = [], {}
        for a in arm_names:
            cur = current_traces(sdir / a, sc["phash"])[0] if (sdir / a).is_dir() else []
            if not cur:
                cells.append("<td>-</td>")
                continue
            turns = parse_turns(cur[0])
            fs = fired_set(turns)
            per_model.setdefault(model_of(a), {})[kind_of(a)] = fs
            st = stats(turns[0]["answer"] if turns else "")
            shape = f"{st['questions']}? {st['table_rows']} rows"
            if kind_of(a) == "plus":
                v = suite_mod.verdict(sc, fs)
                txt = ("fired: " + ", ".join(sorted(fs))) if fs else "nothing fired"
                cells.append(f"<td class='{v}'>{html.escape(txt)}<br>{shape}</td>")
            elif kind_of(a) == "base":
                cells.append(f"<td>{html.escape(', '.join(sorted(fs)) or 'nothing fired')}<br>{shape}</td>")
            else:
                cells.append(f"<td>{shape}</td>")
        for m, d in per_model.items():
            if "base" in d and "plus" in d:
                lost = sorted((d["base"] - d["plus"]) - set(s.add))
                if lost:
                    shifts.setdefault(m, []).append((sc["id"], lost))
        rows.append(
            f"<tr><td><a href='{html.escape(sc['id'], quote=True)}/report.html'>{html.escape(sc['id'])}</a></td><td>{sc.get('lang', '')}</td>"
            f"<td>{html.escape(sc.get('kind', ''))}</td><td>{html.escape(suite_mod.expect_text(sc))}</td>{''.join(cells)}</tr>"
        )
    head = "".join(f"<th>{html.escape(arm_label(a))}<br><small>{html.escape(model_of(a))}</small></th>" for a in arm_names)
    shift_html = ""
    if shifts:
        shift_html = "<div class='shift'><b>Skills that stopped firing after the added skills joined:</b><br>" + "<br>".join(
            f"{html.escape(m)}: " + "; ".join(f"{html.escape(i)} ({html.escape(', '.join(l))})" for i, l in v) for m, v in shifts.items()
        ) + "</div>"
    page = (
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
        f"<title>{html.escape(s.name)}: overview</title><style>{CSS}</style><h1>Skill activation: {html.escape(s.name)}</h1>"
        "<p><a href='overview.html'><b>Overview: what triggered where, for all scenarios</b></a></p>"
        f"<p>Skills under test: <b>{html.escape(', '.join(s.under_test))}</b>. One row per scenario; click one to read the "
        "sessions side by side. '?' counts question marks in the first answer, 'rows' counts table rows (a rough sign of "
        "a ready-made list). Green = expectation met, red = not met, yellow = no fixed expectation.</p>"
        f"{shift_html}<table class='idx'><tr><th>Scenario</th><th>Lang</th><th>Kind</th><th>Expectation</th>{head}</tr>{''.join(rows)}</table>"
    )
    out = s.runs / "index.html"
    out.write_text(page, encoding="utf-8")
    return out


def render_all(s: suite_mod.Suite, only: str | None = None, skill_text: str = "all") -> None:
    for sc in suite_mod.load_scenarios(s):
        if only and sc["id"] != only:
            continue
        if (s.runs / sc["id"]).is_dir():
            print(render_scenario(s, sc, skill_text))
    print(render_index(s))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True)
    ap.add_argument("scenario", nargs="?")
    ap.add_argument("--skill-text", choices=SKILL_TEXT_MODES, default="all", help=SKILL_TEXT_HELP)
    a = ap.parse_args()
    render_all(suite_mod.load(a.suite), a.scenario, a.skill_text)
