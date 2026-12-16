"""Copy the finished pages of one suite into examples/<suite>/ so they can be committed.

  python export_example.py --suite responsible-ai --scenario idea-chatbot-short-nl

Copies overview.html and the report page of the chosen scenario(s). Reports show skill names only by default
(no descriptions, skill text or reference file names); --skill-text under-test keeps the text of the skills under test. Links to scenarios that
are not copied are turned into plain text. Raw traces are NOT copied (they hold machine
paths and session ids). The export stops if a page contains your user name or a home path.
"""

import argparse
import getpass
import re
import shutil
from pathlib import Path

import overview
import render
import suite as suite_mod

HERE = Path(__file__).resolve().parent


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--suite", required=True)
    ap.add_argument("--scenario", action="append", required=True)
    ap.add_argument("--skill-text", choices=render.SKILL_TEXT_MODES, default="names", help=render.SKILL_TEXT_HELP)
    a = ap.parse_args()
    s = suite_mod.load(a.suite)
    overview.build(s)  # make sure the overview matches the current runs
    out = HERE / "examples" / a.suite
    out.mkdir(parents=True, exist_ok=True)
    try:
        export(s, a, out)
    finally:
        shutil.rmtree(out / "_tmp", ignore_errors=True)


def export(s, a, out) -> None:
    scs = {x["id"]: x for x in suite_mod.load_scenarios(s)}
    pages = {"overview.html": s.runs / "overview.html"}
    for sc in a.scenario:  # re-rendered with the full text of the skills under test only
        pages[f"{sc}/report.html"] = render.render_scenario(s, scs[sc], skill_text=a.skill_text, out_dir=out / "_tmp" / sc)
    bad = [re.escape(getpass.getuser()), r"[A-Za-z]:\\Users\\", r"/home/[a-z]", r"AppData"]
    for rel, src in pages.items():
        text = src.read_text(encoding="utf-8")
        # links to scenarios that are not part of the example become plain text
        text = re.sub(r"<a href='([^'/]+)/report\.html'>(.*?)</a>",
                      lambda m: m.group(0) if m.group(1) in a.scenario else m.group(2), text)
        for pat in bad:
            if re.search(pat, text, re.I):
                raise SystemExit(f"{rel}: contains something that looks personal ({pat}); not exported")
        dest = out / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        print(dest)
    shutil.rmtree(out / "_tmp", ignore_errors=True)


if __name__ == "__main__":
    main()
