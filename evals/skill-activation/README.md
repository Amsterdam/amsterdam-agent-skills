# Skill activation evals

A small harness to answer three questions about an agent skill:

1. **Does it fire?** For which prompts does the agent load the skill, and for which does it not?
2. **What does it do?** Does it guide with questions, or hand over ready-made lists?
3. **What changed?** When the skill text is edited, how does the behaviour move?

Each scenario (a prompt a developer might type) is sent to headless Claude Code in a fresh, empty
project that holds only the skills of that setup. The full chat trace is kept, and static HTML pages
show the results side by side. Whether a skill fired is decided in code from the trace (a `Skill` tool
call), not by a model.

## The setups ("arms")

Every scenario runs in up to three setups, per model:

| Arm | Skills installed | Why |
|---|---|---|
| `bare` | none | What the model does on its own |
| `base` | the skills from a lock file | What a project already has (needs `--lock`) |
| `plus` | base + the skill(s) under test | Does the new skill fire among the others? |

Because the skill text is not versioned inside a run, each `plus` arm is named after an 8 character hash
of the exact skill files. Two edits of a skill give two columns you can compare. The text of each tested
version is kept in `runs/<suite>/_versions/<hash>/`.

## Run it

A failed session (timeout, error, cut-off) is saved as `*.jsonl.failed` and retried on the next run.
Skills of your own that leak into sessions can be blocked with `SKILLBENCH_DENY_SKILLS=a,b` (comma list);
auto-memory is switched off for the runs.

Needs Python 3.10 or newer, `pip install -r requirements.txt` (only `pyyaml`), and the `claude` CLI logged in. Runs use your Claude usage, so start
small. Run everything from this folder.

```
python run.py --suite responsible-ai --dry-run                      # list what would run
python run.py --suite responsible-ai --model opus --only idea-chatbot-short-nl
python run.py --suite responsible-ai --model sonnet --lock example
python run.py --suite responsible-ai --no-lock                      # ignore lock files
python run.py --suite responsible-ai --from-version 404b5043        # re-run an earlier skill text
```

Useful flags: `--arm {bare,base,plus,both,all}`, `--only <scenario id>` (repeatable), `--repeats N`,
`--model sonnet|opus`, `--parallel 3`, `--budget` (notional USD cap per call), `--force` (redo finished runs).
`--skill-text {all,under-test,names}` decides what the reports show of skill text (also on `render.py`). Default `all`.
`under-test` keeps the full text of the skills under test only. `names` keeps the skill list in the Skill text tab but each entry says "content left out": no descriptions,
no text, no reference file names. The traces and `_versions/` snapshots in `runs/` always
keep the full text locally; they are gitignored.

Re-running is safe. A (scenario, arm, prompt version) that already has a trace is skipped. A single
session per cell is noisy, so use `--repeats` before drawing conclusions from small differences.

## Where the output goes

```
runs/<suite>/<scenario>/<arm>-<skills hash>__<model>/<n>_<prompt hash>_<time>.jsonl   raw trace
runs/<suite>/<scenario>/report.html     one scenario: models as rows, arms as columns, plus a Skill text tab
runs/<suite>/overview.html              all scenarios: which skills fired where, and when (turn)
runs/<suite>/index.html                 list of scenarios
runs/<suite>/_versions/<hash>/          the skill text that was tested
```

`runs/` is gitignored. Traces hold machine paths and session ids, so never commit them. To publish an
example, run `python export_example.py --suite <name> --scenario <id>`: it copies only the finished pages
into `examples/` and stops if it finds a user name or home path. The export uses `--skill-text names` by default, so the exported reports show skill names only; add
`--skill-text under-test` to keep the text of the skills under test. Skill names, answers and the lock file
name still appear, so read the pages once before committing.

To rebuild the pages from existing traces without new sessions: `python render.py --suite responsible-ai`.

## Suites

A suite is a folder `suites/<name>/` with:

- `suite.yaml`: which skills are tested (`add:`), where to find them (`sources:`), and where local clones
  of other repos live (`repos_root:`, used to find the skills a lock file names).
- `scenarios.yaml`: the prompts.

Paths in `suite.yaml` are relative to the suite folder. The example suite expects the skills of this repo, and
sibling clones of the repos named in a lock file (`repos_root`, by default the folder above this repo).

### Lock files

The base skills come from a lock file in the same format as a project's `skills-lock.json`. Put one in
`locks/` and pass it with `--lock <name>` (with or without `.lock.json`) or `--lock <path>`. `locks/example.lock.json`
is a made-up example that uses the skills of this repo. Copies of real project locks stay local
(`locks/*.local.lock.json` is gitignored). With no `--lock`, there is no base arm.

### Adding scenarios

Add an entry to `scenarios.yaml`. Fields: `id`, `lang` (nl/en), `length`, `persona`, `kind`, `prompt`,
optional `followups` (scripted extra turns), `notes`, and what you expect:

- `expect: [skill-a]`: these skills should fire
- `expect_not: [skill-b]`: these should not
- `expect_fire: yes|no|maybe`: the short form for the skill under test

Keep scenarios generic: no real project, system or person. Editing a prompt counts as a new scenario
version (new prompt hash); old results stay. To start a new suite, copy a suite folder.

## What the pages show

- **Fired / did not fire** per cell, with the skills that were called. Attempts blocked by the harness
  are listed as "blocked" and do not count.
- **Cost per session** (whole conversation): new input tokens, tokens re-read from cache (much cheaper),
  output tokens, steps, seconds and the notional cost in euros (rate 0.92 per dollar, override with `SKILLBENCH_EUR_PER_USD`). The overview adds the median and total per column.
- **Overview layout:** top rows compare columns, first what fired (fired, expected-and-did, stayed quiet-and-did),
  then what it cost (tokens and money), in one table split by purple bars. Scenarios below are grouped into
  "expected to fire", "should stay quiet" and "no fixed expectation".
- **Answer text** per cell, so you can see whether it asked questions or listed risks.
- **Skill text** tab with the exact version that was tested.
- Counts such as words, questions and list or table rows, as rough signals only. Read the answers.

## Questions this setup is meant to answer

| Question | Where to look |
|---|---|
| Does a skill fire when it should, and stay quiet when it should not? | Overview: the fired rows on top and the grouped scenarios below; control scenarios |
| What does a skill cost over a whole session, with and without it? | Cost line per cell, median and total per column. Whether the outcome was usable still needs a human reading the answers |
| How does an edit to a skill change behaviour? | The `plus` columns, one per skill text version |

`claude plugin eval` was considered and left out: this harness has to extend to other assistants
(for example Copilot), so it only relies on traces and fixed prompts.

## Tests

    python -m unittest discover tests

They cover how "fired" and "blocked" are read from a trace, failed runs, expectations and the cost sums.
No Claude session is started.

## Isolation and limits

- Runs use `--setting-sources project`, a read-only tool set, and a deny list for skills that would
  otherwise leak in from the user's own setup or Claude Code built-ins.
- Costs shown are notional API-equivalent figures. On a subscription the real limit is your allowance.
- Results are for the models and skill texts at the time of the run. Do not compare models on one
  session per cell.
