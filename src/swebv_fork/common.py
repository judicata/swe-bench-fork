"""Paths, file helpers and the task model shared by every command."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import yaml

ROOT = Path(os.environ.get("SWEBV_FORK_ROOT", Path(__file__).resolve().parents[2]))
TASKS = ROOT / "tasks"
BUILD = ROOT / "build"
RUNS = ROOT / "runs"
PINS = ROOT / "pins.yaml"
CATEGORIES = ROOT / "categories.yaml"
BUG_SPLIT = ROOT / "bug_split.tsv"  # each original bug: ISSUE / ADJACENT / UNCLEAR
BUG_LINKS = ROOT / "bug_links.tsv"  # which issue bugs an official test checking the task catches

PASSES = ("a", "b", "c")
HIDDEN_PREFIX = "test_zz_hidden_"


def read_text(path: Path) -> str:
    # newline="" keeps CRLF inside patches verbatim
    with open(path, newline="") as fh:
        return fh.read()


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as fh:
        fh.write(text)


def load_yaml(path: Path):
    return yaml.safe_load(read_text(path))


def dump_yaml(data) -> str:
    class _D(yaml.SafeDumper):
        pass

    def _str(dumper, s):
        return dumper.represent_scalar(
            "tag:yaml.org,2002:str", s, style="|" if "\n" in s else None
        )

    _D.add_representer(str, _str)
    return yaml.dump(data, Dumper=_D, sort_keys=False, allow_unicode=True, width=100)


def load_json(path: Path):
    return json.loads(read_text(path))


def dump_json(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(Path(path).read_bytes())


def pins() -> dict:
    return load_yaml(PINS)


def categories() -> dict:
    return load_yaml(CATEGORIES)


def category_ids() -> list[str]:
    return [c["id"] for c in categories()["categories"]]


def bug_of(record_id: str) -> str:
    """The bug a record tests: records B1a and B1b are parts of bug B1."""
    import re

    m = re.match(r"([BR]\d+)", record_id)
    return m.group(1) if m else record_id


def bugs_of(record: dict) -> list[str]:
    """Every bug a record tests: its own (B1a -> B1) plus any `also_covers`."""
    return [bug_of(str(record.get("id")))] + list(record.get("also_covers") or [])


def bug_split() -> dict[tuple[str, str], dict]:
    """(instance, bug) -> {"class": ISSUE|ADJACENT|UNCLEAR, "scope": issue|adjacent, "reason"}."""
    import csv

    to_scope = {c: s["id"] for s in categories()["bug_scopes"] for c in s["from"]}
    out = {}
    if not BUG_SPLIT.exists():
        return out  # build.py then reports every original bug as unruled
    with open(BUG_SPLIT, newline="") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            out[(r["item"], r["bug"])] = {"class": r["class"], "scope": to_scope.get(r["class"]), "reason": r.get("reason", "")}
    return out


def bug_links() -> dict[tuple[str, str], dict]:
    """(instance, bug) -> {"backed": bool, "tests", "reason"}.

    An issue bug is backed when a SWE-bench hidden test that checks what the task asks
    for fails on the original code because of it (bug_links.tsv, column category =
    "task"; "none" and "beyond" are not backed).
    """
    import csv

    out = {}
    if not BUG_LINKS.exists():
        return out
    with open(BUG_LINKS, newline="") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            out[(r["item"], r["bug"])] = {"backed": r["category"] == "task", "tests": r.get("linked_tests", ""), "reason": r.get("reason", "")}
    return out


def task_aligned_ids() -> list[str]:
    return [c["id"] for c in categories()["categories"] if c.get("task_aligned")]


def instance_ids() -> list[str]:
    return sorted(d.name for d in TASKS.iterdir() if (d / "upstream" / "task.yaml").exists())


class Task:
    """One instance's directory: upstream files plus the fork's own inputs."""

    def __init__(self, instance_id: str):
        self.id = instance_id
        self.dir = TASKS / instance_id
        self.up = self.dir / "upstream"
        if not (self.up / "task.yaml").exists():
            raise KeyError(f"no task {instance_id} under {TASKS}")

    # upstream ---------------------------------------------------------------
    @property
    def meta(self) -> dict:
        return load_yaml(self.up / "task.yaml")

    @property
    def tests(self) -> dict:
        return load_json(self.up / "tests.json")

    @property
    def gold_patch(self) -> str:
        return read_text(self.up / "gold.patch")

    @property
    def test_patch(self) -> str:
        return read_text(self.up / "test.patch")

    @property
    def repaired_test_patch_path(self) -> Path:
        return self.dir / "repair" / "test.patch"

    @property
    def repaired_test_patch(self) -> str:
        """The test patch passes B, C and R apply: upstream's, unless repair/test.patch
        fixes a setup defect (e.g. a test importing a name only the official fix adds)."""
        p = self.repaired_test_patch_path
        return read_text(p) if p.exists() else self.test_patch

    @property
    def eval_sh(self) -> str:
        return read_text(self.up / "eval.sh")

    @property
    def problem_statement(self) -> str:
        return read_text(self.up / "problem_statement.md")

    @property
    def hints(self) -> str:
        p = self.up / "hints.md"
        return read_text(p) if p.exists() else ""

    def upstream_instance(self) -> dict:
        """The row as the stock harness expects it (pass A is exactly this)."""
        m = self.meta
        row = {
            "instance_id": self.id,
            "repo": m["repo"],
            "base_commit": m["base_commit"],
            "environment_setup_commit": m["environment_setup_commit"],
            "version": m["version"],
            "created_at": m.get("created_at", ""),
            "difficulty": m.get("difficulty", ""),
            "image": m["image"],
            "log_parser": m["log_parser"],
            "eval_type": m["eval_type"],
            "patch": self.gold_patch,
            "test_patch": self.test_patch,
            "eval_script": self.eval_sh,
            "problem_statement": self.problem_statement,
            "hints_text": self.hints,
        }
        row.update(self.tests)
        return row

    # fork inputs ------------------------------------------------------------
    @property
    def categorized_patch_path(self) -> Path:
        return self.dir / "categorized.patch"

    @property
    def categories_path(self) -> Path:
        return self.dir / "categories.json"

    @property
    def extra_dir(self) -> Path:
        return self.dir / "extra"

    @property
    def bugs_path(self) -> Path:
        return self.extra_dir / "bugs.yaml"

    @property
    def extra_patch_path(self) -> Path:
        return self.extra_dir / "tests.patch"

    @property
    def expected_path(self) -> Path:
        return self.dir / "expected.json"

    def categories(self) -> dict:
        return load_json(self.categories_path)

    def bugs(self) -> list[dict]:
        if not self.bugs_path.exists():
            return []
        return (load_yaml(self.bugs_path) or {}).get("bugs") or []

    def extra_patch(self) -> str:
        p = self.extra_patch_path
        return read_text(p) if p.exists() else ""

    def has_extra(self) -> bool:
        return bool(self.bugs())
