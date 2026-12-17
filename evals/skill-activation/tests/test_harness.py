"""Tests for the parts of the harness that decide what the pages claim.

Run from evals/skill-activation:  python -m unittest discover tests
No Claude session is started.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import render  # noqa: E402
import run  # noqa: E402
import suite as suite_mod  # noqa: E402


def write_trace(path: Path, events: list) -> Path:
    path.write_text("\n".join(e if isinstance(e, str) else json.dumps(e) for e in events), encoding="utf-8")
    return path


def skill_call(call_id: str, name: str) -> dict:
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": call_id, "name": "Skill", "input": {"skill": name}}]}}


def tool_result(call_id: str, content: str, is_error: bool = False) -> dict:
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": call_id, "content": content, "is_error": is_error}]}}


TURN = {"type": "bench_turn", "turn": 0, "user": "hello"}
RESULT = {"type": "result", "result": "answer", "total_cost_usd": 0.5, "duration_ms": 2000, "num_turns": 3,
          "usage": {"input_tokens": 5, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000, "output_tokens": 50}}


class FiredDetection(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def turns(self, events):
        return render.parse_turns(write_trace(self.tmp / "t.jsonl", events))

    def test_skill_call_counts_as_fired(self):
        t = self.turns([TURN, skill_call("1", "alpha"), tool_result("1", "Launching skill"), RESULT])
        self.assertEqual(render.fired_set(t), {"alpha"})

    def test_blocked_skill_is_not_fired_but_listed(self):
        t = self.turns([TURN, skill_call("1", "alpha"), tool_result("1", "blocked by permission rule", is_error=True), RESULT])
        self.assertEqual(render.fired_set(t), set())
        self.assertEqual(t[0]["blocked"], ["alpha"])

    def test_same_skill_blocked_twice_does_not_crash(self):
        t = self.turns([TURN, skill_call("1", "alpha"), skill_call("2", "alpha"),
                        tool_result("1", "blocked", True), tool_result("2", "blocked", True), RESULT])
        self.assertEqual(render.fired_set(t), set())

    def test_error_that_is_not_a_block_still_counts(self):
        t = self.turns([TURN, skill_call("1", "alpha"), tool_result("1", "unknown skill", True), RESULT])
        self.assertEqual(render.fired_set(t), {"alpha"})

    def test_corrupt_line_is_skipped(self):
        t = self.turns([TURN, "{not json", skill_call("1", "alpha"), RESULT])
        self.assertEqual(render.fired_set(t), {"alpha"})

    def test_session_totals_add_up_over_turns(self):
        t = self.turns([TURN, RESULT, {**TURN, "turn": 1}, RESULT])
        tot = render.session_totals(t)
        self.assertEqual((tot["fresh"], tot["cache_write"], tot["cache_read"], tot["out"]), (10, 200, 2000, 100))
        self.assertAlmostEqual(tot["cost"], 1.0)
        self.assertEqual(tot["input"], 210)


class FailedRuns(unittest.TestCase):
    def test_harness_error_and_error_result_are_failures(self):
        self.assertTrue(run.is_failed([{"type": "harness_error"}]))
        self.assertTrue(run.is_failed([{"type": "result", "is_error": True}]))

    def test_clean_session_is_not_a_failure(self):
        self.assertFalse(run.is_failed([TURN, RESULT]))

    def test_failed_trace_is_not_counted_as_current(self):
        d = Path(tempfile.mkdtemp())
        (d / "1_abc123_2026-01-01_1200.jsonl.failed").write_text("{}", encoding="utf-8")
        (d / "2_abc123_2026-01-01_1200.jsonl").write_text("{}", encoding="utf-8")
        cur, old = render.current_traces(d, "abc123")
        self.assertEqual([p.name for p in cur], ["2_abc123_2026-01-01_1200.jsonl"])
        self.assertEqual(old, [])


class Expectations(unittest.TestCase):
    def test_verdict(self):
        sc = {"expect": ["a"], "expect_not": ["b"]}
        self.assertEqual(suite_mod.verdict(sc, {"a"}), "fired")
        self.assertEqual(suite_mod.verdict(sc, set()), "nofire")
        self.assertEqual(suite_mod.verdict(sc, {"a", "b"}), "nofire")
        self.assertEqual(suite_mod.verdict({}, {"a"}), "unk")

    def test_expect_fire_short_form_maps_to_skill_under_test(self):
        root = Path(tempfile.mkdtemp())
        (root / "skills" / "x").mkdir(parents=True)
        (root / "skills" / "x" / "SKILL.md").write_text("---\nname: x\n---\n", encoding="utf-8")
        sdir = root / "suites" / "t"
        sdir.mkdir(parents=True)
        (sdir / "suite.yaml").write_text("sources:\n  - ../../skills\nadd: [x]\nscenarios: s.yaml\n", encoding="utf-8")
        (sdir / "s.yaml").write_text(
            "scenarios:\n"
            "  - {id: a, prompt: p, expect_fire: yes}\n"
            "  - {id: b, prompt: p, expect_fire: no}\n"
            "  - {id: c, prompt: p, expect_fire: maybe}\n"
            "  - {id: d, prompt: p, expect: [y]}\n", encoding="utf-8")
        old = suite_mod.SUITES, suite_mod.RUNS
        suite_mod.SUITES, suite_mod.RUNS = root / "suites", root / "runs"
        try:
            sc = {x["id"]: x for x in suite_mod.load_scenarios(suite_mod.load("t"))}
        finally:
            suite_mod.SUITES, suite_mod.RUNS = old
        self.assertEqual(sc["a"]["expect"], ["x"])
        self.assertEqual(sc["b"]["expect_not"], ["x"])
        self.assertNotIn("expect", sc["c"])
        self.assertEqual(sc["d"]["expect"], ["y"])

    def test_prompt_hash_changes_with_prompt_and_followups(self):
        base = suite_mod.prompt_hash({"prompt": "a"})
        self.assertNotEqual(base, suite_mod.prompt_hash({"prompt": "b"}))
        self.assertNotEqual(base, suite_mod.prompt_hash({"prompt": "a", "followups": ["x"]}))


class Display(unittest.TestCase):
    def test_model_order_puts_unknown_models_last(self):
        self.assertEqual(sorted(["zzz", "sonnet", "opus", "aaa"], key=render.model_rank), ["opus", "sonnet", "aaa", "zzz"])

    def test_euro_conversion(self):
        self.assertEqual(render.eur(1.0), f"€{render.EUR_PER_USD:.2f}")


if __name__ == "__main__":
    unittest.main()
