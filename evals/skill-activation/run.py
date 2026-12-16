"""Run a suite's scenarios through headless Claude Code and keep the traces.

A suite (see suite.py and suites/<name>/suite.yaml) says which skills are installed and
which scenarios are sent. Each run happens in a fresh temp project that holds only the
skills of that arm:
  bare  no skills at all
  base  the suite's base skills (what a project already has)
  plus  the base skills plus the added skills under test
Every run is one or more `claude -p` calls, so it uses your Claude usage: start small
with --only and --repeats 1.

Examples (from this folder):
  python run.py --suite responsible-ai --dry-run
  python run.py --suite responsible-ai --model opus --only idea-chatbot-short-nl
  python run.py --suite responsible-ai --model opus --arm plus
  python run.py --suite responsible-ai --model opus --arm all

Output (see render.py for the pages):
  runs/<suite>/<scenario>/<arm>-<skills hash>__<model>/<n>_<prompt hash>_<stamp>.jsonl
  runs/<suite>/<scenario>/report.html     the scenario, arms side by side
  runs/<suite>/index.html                 overview
  runs/<suite>/_versions/<hash>/          the exact skill text that was tested

Re-running is safe: a (scenario, arm, repeat, prompt version) that already has a trace is
skipped (use --force to redo). Edit a prompt and it counts as new; old results stay.
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import render
import suite as suite_mod

HERE = Path(__file__).resolve().parent

# No code is written in these runs, so keep the tool set small and read-only.
ALLOWED = ["Skill", "Read", "Glob", "Grep"]
# Skills that leak into every session (your own user-level ones and Claude Code built-ins).
# They are denied unless the suite itself installs a skill with that name.
# Claude Code built-ins first; add your own user-level skills with SKILLBENCH_DENY_SKILLS=a,b,c
LEAKING_SKILLS = [
    "deep-research", "update-config", "verify", "debug", "code-review", "simplify", "batch",
    "fewer-permission-prompts", "loop", "schedule", "claude-api", "run", "init", "security-review",
    "keybindings-help", "workflow-authoring", "plugin-authoring", "eval-builder", "ship-local", "steward",
] + [x.strip() for x in os.environ.get("SKILLBENCH_DENY_SKILLS", "").split(",") if x.strip()]
# Same ignore list for hashing, snapshots and the temp project, so junk never counts as a skill change.
SKILL_IGNORE = ("evals", ".venv", "__pycache__", "*.pyc", "node_modules", ".git")
TOOLS_DENIED = ["Bash", "Write", "Edit", "NotebookEdit", "WebFetch", "WebSearch", "Agent"]

lock = threading.Lock()


def git_state(path: Path) -> dict:
    def git(*a):
        try:
            r = subprocess.run(["git", "-C", str(path), *a], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return ""
        return r.stdout.strip() if r.returncode == 0 else ""
    return {
        "commit": git("rev-parse", "--short", "HEAD"),
        "branch": git("branch", "--show-current"),
        "uncommitted_files": len(git("status", "--porcelain", "--", ".").splitlines()),
    }


def register_version(s: suite_mod.Suite, skills: dict, h: str) -> None:
    """Keep the exact skill text of this set, once, under runs/<suite>/_versions/<hash>/."""
    vdir = s.runs / "_versions" / h
    if (vdir / "meta.json").exists():
        return
    for name, path in skills.items():
        shutil.copytree(path, vdir / "skills-snapshot" / name, ignore=shutil.ignore_patterns(*SKILL_IGNORE), dirs_exist_ok=True)
    first = next(iter(skills.values()))
    (vdir / "meta.json").write_text(json.dumps({
        "first_seen": time.strftime("%Y-%m-%d %H:%M"), "skills": list(skills),
        "under_test": [n for n in skills if n in s.add], "git": git_state(first.parent),
    }, indent=2), encoding="utf-8")


def make_project(skills: dict) -> Path:
    root = Path(tempfile.mkdtemp(prefix="skillbench-"))
    (root / "README.md").write_text("# Demo project\n\nWork in progress.\n", encoding="utf-8")
    for name, path in skills.items():
        shutil.copytree(path, root / ".claude" / "skills" / name, ignore=shutil.ignore_patterns(*SKILL_IGNORE))
    return root


def claude_call(cwd: Path, prompt: str, session_id: str | None, args, arm: str, denied: list[str]) -> list[dict]:
    cmd = [
        shutil.which("claude") or "claude",
        "-p",
        "--output-format", "stream-json",
        "--verbose",
        "--setting-sources", "project",  # keep the user's own settings out of the test
        "--permission-mode", "default",
        "--allowedTools", *ALLOWED,
        "--disallowedTools", *denied,
        "--max-budget-usd", str(args.budget),
    ]
    if arm == "bare":
        cmd += ["--disable-slash-commands"]  # no skills at all, built-ins included
    if args.model:
        cmd += ["--model", args.model]
    if session_id:
        cmd += ["--resume", session_id]
    env = {**os.environ, "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}  # keep personal auto-memory out of the test
    try:
        proc = subprocess.run(
            cmd, input=prompt, cwd=cwd, capture_output=True, text=True, encoding="utf-8", timeout=args.timeout, env=env,
        )
    except subprocess.TimeoutExpired:
        return [{"type": "harness_error", "stderr": f"timeout after {args.timeout}s", "code": -1}]
    events = []
    for line in proc.stdout.splitlines():
        line = line.strip()
        if line.startswith("{"):
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    if proc.returncode != 0 and not events:
        events.append({"type": "harness_error", "stderr": proc.stderr[-2000:], "code": proc.returncode})
    elif not any(e.get("type") == "result" for e in events):
        events.append({"type": "harness_error", "stderr": "no result event (run was cut off)", "code": proc.returncode})
    return events


def is_failed(events: list[dict]) -> bool:
    """A session counts as failed on a harness error (timeout, cut off) or a result flagged as an error."""
    return any(e.get("type") == "harness_error" or (e.get("type") == "result" and e.get("is_error")) for e in events)


def session_of(events: list[dict]) -> str | None:
    sid = None
    for e in events:
        sid = e.get("session_id") or sid
    return sid


def run_one(sc: dict, arm: str, skills: dict, trace: Path, args) -> list[dict]:
    root = make_project(skills)
    denied = [f"Skill({n})" for n in LEAKING_SKILLS if n not in skills] + TOOLS_DENIED
    try:
        all_events: list[dict] = []
        session = None
        for i, text in enumerate([sc["prompt"]] + list(sc.get("followups") or [])):
            ev = claude_call(root, text, session, args, arm, denied)
            all_events.append({"type": "bench_turn", "turn": i, "user": text})
            all_events.extend(ev)
            session = session_of(ev) or session
            if not session:
                break
        trace.parent.mkdir(parents=True, exist_ok=True)
        failed = is_failed(all_events)
        if failed:  # keep it for inspection, but under a name that is not counted as done, so a re-run retries it
            trace = trace.with_name(trace.name + ".failed")
        trace.write_text("\n".join(json.dumps(e, ensure_ascii=False) for e in all_events), encoding="utf-8")
        return render.parse_turns(trace)
    finally:
        shutil.rmtree(root, ignore_errors=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True, help="folder name under suites/")
    ap.add_argument("--lock", help="base skills from this lock file (a name in locks/ or a path); adds to the suite's own base list")
    ap.add_argument("--no-lock", action="store_true", help="ignore lock files, use only the suite's own base list")
    ap.add_argument("--from-version", help="take skills from the snapshot of an earlier skill-set hash instead of the working tree")
    ap.add_argument("--only", action="append", help="scenario id (repeatable)")
    ap.add_argument("--arm", choices=["bare", "base", "plus", "both", "all"], default="all",
                    help="all = bare + base + plus (default), both = base + plus. base = the lock's skills only, plus = lock + added skills")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--model", default="sonnet", help="model alias or id passed to claude --model")
    ap.add_argument("--budget", type=float, default=2.0, help="notional max USD per claude call")
    ap.add_argument("--timeout", type=int, default=900, help="seconds per claude call")
    ap.add_argument("--parallel", type=int, default=3, help="sessions at the same time")
    ap.add_argument("--dry-run", action="store_true", help="only list what would run")
    ap.add_argument("--skill-text", choices=render.SKILL_TEXT_MODES, default="all", help=render.SKILL_TEXT_HELP)
    ap.add_argument("--force", action="store_true", help="redo runs that already have a trace")
    args = ap.parse_args()

    if args.lock and args.no_lock:
        sys.exit("use either --lock or --no-lock, not both")
    s = suite_mod.load(args.suite, lock=args.lock, no_lock=args.no_lock, from_version=args.from_version)
    scenarios = suite_mod.load_scenarios(s)
    if args.only:
        known = {x["id"] for x in scenarios}
        for i in args.only:
            if i not in known:
                sys.exit(f"unknown scenario id: {i}")
    todo = [x for x in scenarios if not args.only or x["id"] in args.only]

    arms = {"bare": ["bare"], "base": ["base"], "plus": ["plus"], "both": ["base", "plus"], "all": ["bare", "base", "plus"]}[args.arm]
    if not s.base:
        arms = [a for a in arms if a != "base"]  # no lock, no base skills: base would equal "no skills"
    model_tag = args.model.replace("/", "-").replace(":", "-")

    sets, arm_dirs = {}, {}
    for arm in arms:
        sets[arm] = s.skills_for(arm)
        h = suite_mod.skills_hash(sets[arm]) if sets[arm] else ""
        arm_dirs[arm] = f"{arm}-{h}__{model_tag}" if h else f"{arm}__{model_tag}"
        if sets[arm] and not args.dry_run:
            register_version(s, sets[arm], h)

    print(f"suite {s.name}, model {args.model}, lock file: {s.lock_used or 'none'}")
    for arm in arms:
        print(f"  arm {arm}: {', '.join(sets[arm]) or '(no skills)'}")
    for m in s.missing:
        print(f"  WARNING: skill not found locally, left out: {m}")

    stamp = time.strftime("%Y-%m-%d_%H%M")
    jobs = []
    for sc in todo:
        for arm in arms:
            d = s.runs / sc["id"] / arm_dirs[arm]
            for n in range(1, args.repeats + 1):
                if not args.force and list(d.glob(f"{n}_{sc['phash']}_*.jsonl")):
                    continue
                jobs.append((sc, arm, n, d / f"{n}_{sc['phash']}_{stamp}.jsonl"))
    if not args.dry_run:
        for arm in arms:  # note what each arm used, so the report can label its rows
            for sc in todo:
                d = s.runs / sc["id"] / arm_dirs[arm]
                d.mkdir(parents=True, exist_ok=True)
                (d / "arm.json").write_text(json.dumps({
                    "kind": arm, "skills": list(sets[arm]), "added": list(s.add),
                    "lock": s.lock_used, "from_version": args.from_version,
                }, indent=2), encoding="utf-8")
    total = len(todo) * len(arms) * args.repeats
    print(f"{len(jobs)} runs to do ({total - len(jobs)} already done)", flush=True)

    if args.dry_run:
        for sc, arm, n, trace in jobs:
            print(f"  would run {sc['id']} {arm} #{n} -> {trace.relative_to(HERE)}")
        return

    done = [0]

    def work(job):
        sc, arm, n, trace = job
        turns = run_one(sc, arm, sets[arm], trace, args)
        called = sorted({x for t in turns for x in t["skills"]})
        cost = sum(t["cost"] for t in turns)
        errs = [t["error"] for t in turns if t.get("error")]
        with lock:
            done[0] += 1
            msg = f"[{done[0]}/{len(jobs)}] {sc['id']} {arm} #{n}: skills called {called or 'none'}, notional cost {render.eur(cost)}"
            if errs:
                msg += f"   ERROR: {errs}"
            if arm == "bare" and called:
                msg += "   WARNING: bare run called a skill, isolation leaking"
            print(msg, flush=True)
            render.render_scenario(s, sc, args.skill_text)
            render.render_index(s)

    with ThreadPoolExecutor(max_workers=max(1, args.parallel)) as ex:
        list(ex.map(work, jobs))
    try:  # the overview of all scenarios; never let it break a finished run
        import overview
        overview.build(s)
    except Exception:  # noqa: BLE001
        print("  (overview not updated, the sessions themselves are saved)")
        traceback.print_exc()
    print(f"done. open {s.runs / 'overview.html'} (all scenarios) or {s.runs / 'index.html'}")


if __name__ == "__main__":
    main()
