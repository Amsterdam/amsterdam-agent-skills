"""Suites: which skills are installed in a test and which scenarios are sent.

A suite is a folder under suites/<name>/ with a suite.yaml:

  sources:                  # folders that contain skill folders, searched in order
    - ../../../../skills
  repos_root: ../../../../..   # where local clones of lock-file repos live (<root>/<repo name>/skills)
  base_lock: base-skills.lock.json   # optional, same shape as a project's skills-lock.json
  base: [skill-a, skill-b]  # optional, extra base skills by name
  add: [skill-under-test]   # the skill(s) being tested
  scenarios: scenarios.yaml

All paths are relative to the suite folder. Nothing is ever downloaded or written to
the source folders: skills are only read and copied into a temp project.

Arms:  bare = no skills,  base = base skills only,  plus = base skills + the added ones.
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
SUITES = HERE / "suites"
LOCKS = HERE / "locks"   # shared lock files (same shape as a project's skills-lock.json)
RUNS = HERE / "runs"


@dataclass
class Suite:
    name: str
    dir: Path
    cfg: dict
    runs: Path
    add: dict = field(default_factory=dict)    # name -> Path
    base: dict = field(default_factory=dict)   # name -> Path
    missing: list = field(default_factory=list)
    lock_used: str | None = None

    @property
    def under_test(self) -> list[str]:
        return list(self.add)

    def skills_for(self, arm: str) -> dict:
        if arm == "bare":
            return {}
        if arm == "base":
            return dict(self.base)
        return {**self.add, **self.base}  # plus: added skills first, then base (keeps hashes stable)


def _rel(suite_dir: Path, p: str) -> Path:
    return (suite_dir / p).resolve()


def _find(name: str, repo: str | None, sources: list[Path], repos_root: Path | None, override: Path | None = None) -> Path | None:
    if override and (override / name / "SKILL.md").is_file():
        return override / name
    cands = []
    if repo and repos_root:
        last = repo.split("/")[-1]
        cands += [repos_root / last / "skills", repos_root / last / ".agents" / "skills"]
    cands += sources
    if repos_root:  # last resort: a hydrated copy (.agents/skills) in any local repo
        cands += sorted(repos_root.glob("*/.agents/skills"))
    for c in cands:
        if (c / name / "SKILL.md").is_file():
            return c / name
    return None


def locate_lock(value: str) -> Path:
    """--lock accepts a path, or a name in locks/ (with or without .lock.json)."""
    for c in (Path(value), LOCKS / value, LOCKS / f"{value}.lock.json", LOCKS / f"{value}.json"):
        if c.is_file():
            return c.resolve()
    avail = ", ".join(sorted(p.name for p in LOCKS.glob("*.json"))) or "none"
    raise SystemExit(f"lock file not found: {value} (in locks/: {avail})")


def load(name: str, lock: str | None = None, no_lock: bool = False, from_version: str | None = None) -> Suite:
    """lock: a lock file (name or path) that replaces the suite's base_lock for this run.
    no_lock: ignore every lock file, use only the suite's own `base:` names.
    from_version: take skills from runs/<suite>/_versions/<hash>/skills-snapshot first, so an
    earlier version of the skill text can be run again after the working tree has moved on."""
    d = SUITES / name
    if not (d / "suite.yaml").is_file():
        raise SystemExit(f"no such suite: {name} (looked for {d / 'suite.yaml'})")
    cfg = yaml.safe_load((d / "suite.yaml").read_text(encoding="utf-8")) or {}
    sources = [_rel(d, s) for s in cfg.get("sources", [])]
    repos_root = _rel(d, cfg["repos_root"]) if cfg.get("repos_root") else None
    s = Suite(name=name, dir=d, cfg=cfg, runs=RUNS / name)
    override = None
    if from_version:
        override = s.runs / "_versions" / from_version / "skills-snapshot"
        if not override.is_dir():
            raise SystemExit(f"no snapshot for version {from_version} in {s.runs / '_versions'}")

    for n in cfg.get("add", []):
        p = _find(n, None, sources, repos_root, override)
        (s.add.__setitem__(n, p) if p else s.missing.append(f"add: {n}"))

    base_entries: list[tuple[str, str | None]] = [(n, None) for n in cfg.get("base", [])]
    lock_path = None
    if not no_lock:
        lock_path = locate_lock(lock) if lock else (_rel(d, cfg["base_lock"]) if cfg.get("base_lock") else None)
    s.lock_used = lock_path.name if lock_path else None
    if lock_path:
        data = json.loads(lock_path.read_text(encoding="utf-8"))
        base_entries += [(n, v.get("source")) for n, v in data.get("skills", {}).items()]
    for n, repo in base_entries:
        if n in s.add or n in s.base:
            continue
        p = _find(n, repo, sources, repos_root, override)
        (s.base.__setitem__(n, p) if p else s.missing.append(f"base: {n} ({repo or 'sources'})"))
    return s


_HASHES: dict = {}


def skills_hash(skills: dict) -> str:
    """Fingerprint of the exact skill text (not committed anywhere, so a content hash)."""
    key = tuple((n, str(p)) for n, p in skills.items())
    if key not in _HASHES:  # snapshots never change, and one process is short: cache per process
        _HASHES[key] = _skills_hash(skills)
    return _HASHES[key]


def _skills_hash(skills: dict) -> str:
    h = hashlib.sha256()
    for name, path in skills.items():
        for f in sorted(p for p in path.rglob("*") if p.is_file() and "evals" not in p.relative_to(path).parts):
            h.update(str(f.relative_to(path.parent)).encode())
            h.update(f.read_bytes())
    return h.hexdigest()[:8]


def prompt_hash(sc: dict) -> str:
    return hashlib.sha256(("\n".join([sc["prompt"], *(sc.get("followups") or [])])).encode()).hexdigest()[:6]


def load_scenarios(s: Suite) -> list[dict]:
    """Read the suite's scenarios. YAML turns an unquoted yes/no into true/false; map it back.

    Expectations: `expect: [skill, ...]` must fire, `expect_not: [skill, ...]` must not fire.
    The older `expect_fire: yes|no|maybe` means: the added skill(s) should / should not fire.
    """
    items = yaml.safe_load((s.dir / s.cfg.get("scenarios", "scenarios.yaml")).read_text(encoding="utf-8"))["scenarios"]
    for sc in items:
        ef = {True: "yes", False: "no"}.get(sc.get("expect_fire"), sc.get("expect_fire"))
        if "expect" not in sc and "expect_not" not in sc:
            if ef == "yes":
                sc["expect"] = s.under_test
            elif ef == "no":
                sc["expect_not"] = s.under_test
        sc["phash"] = prompt_hash(sc)
    return items


def expect_text(sc: dict) -> str:
    parts = []
    if sc.get("expect"):
        parts.append("should fire: " + ", ".join(sc["expect"]))
    if sc.get("expect_not"):
        parts.append("should not fire: " + ", ".join(sc["expect_not"]))
    return "; ".join(parts) or "no fixed expectation"


def verdict(sc: dict, fired: set) -> str:
    """'fired' (met), 'nofire' (not met) or 'unk' (no expectation)."""
    if not sc.get("expect") and not sc.get("expect_not"):
        return "unk"
    ok = all(e in fired for e in sc.get("expect", [])) and not any(x in fired for x in sc.get("expect_not", []))
    return "fired" if ok else "nofire"
