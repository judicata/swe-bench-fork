"""Find one test's status and failure text in a harness test_output.txt.

Scoring uses its corrected Django reading; validation (full repository only)
uses it to check failure signatures: status must be FAILED (an assertion
failure, never ERROR) and the message regex must match the test's own failure
block, not merely somewhere in the log.
"""

from __future__ import annotations

import re

from swebench.harness.constants import END_TEST_OUTPUT, START_TEST_OUTPUT
from swebench.harness.grading import get_logs_eval
from swebench.harness.utils import make_test_spec


ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def test_region(text: str) -> str:
    text = ANSI.sub("", text)  # some images run pytest with colour on
    s = text.find(START_TEST_OUTPUT)
    e = text.rfind(END_TEST_OUTPUT)
    return text[s:e] if s != -1 and e > s else text


# Django: a test that fails only in a subtest prints no status of its own, so the
# next test's header lands on its line ("a (m.C) ... b (m.C) ... ok") and the
# harness's parser files neither name (seen in django-11477 and django-14315).
_DJ_HEADER = re.compile(r"(\w+ \([\w.]+\)) \.\.\. ")
# a result with other output glued after it, e.g. "x (m.C) ... okSystem check identified ..."
_DJ_GLUED = re.compile(r"^(.*? \.\.\. (?:ok|FAIL|ERROR))(\S.*)$")
_DJ_BLOCK = re.compile(r"^(FAIL|ERROR): (\w+ \([\w.]+\))", re.M)


def django_corrected(region: str) -> dict[str, str]:
    """The harness's parse_log_django, corrected for interleaved header lines.

    A line
    holding several "name (module.Class) ... " headers is split so each stands alone
    and the trailing status goes only to the last; output glued right after a
    status ("... okSystem check ...") is moved to its own line; then a test named by a
    "FAIL: name (module.Class)" / "ERROR: ..." block (subtest suffix or not) is failed,
    whatever its header line says.
    """
    from swebench.harness.log_parsers.python import parse_log_django

    lines = []
    for line in region.split("\n"):
        heads = list(_DJ_HEADER.finditer(line))
        if len(heads) > 1:
            lines += [h.group(1) + " ... " for h in heads[:-1]]
            line = line[heads[-1].start():]
        glued = _DJ_GLUED.match(line) if heads else None
        if glued:  # the stray text goes on a line of its own
            lines += [glued.group(1), glued.group(2)]
        else:
            lines.append(line)
    sm = parse_log_django("\n".join(lines), None)
    for kind, name in _DJ_BLOCK.findall(region):
        sm[name] = "FAILED" if kind == "FAIL" else "ERROR"
    return sm


def statuses(instance: dict, log_path: str, corrected: bool = False) -> tuple[dict[str, str], bool]:
    """Per-test statuses as the harness reads them; with corrected=True (passes B, C
    and R), Django logs are read with interleaved header lines split."""
    sm, found = get_logs_eval(make_test_spec(instance), log_path)
    if corrected and found and instance["log_parser"] == "parse_log_django":
        with open(log_path) as f:
            text = f.read()
        # the harness's own slice (get_logs_eval); found=True means both markers exist
        sm = django_corrected(text.split(START_TEST_OUTPUT)[1].split(END_TEST_OUTPUT)[0])
    return sm, found


def _blocks_django(region: str):
    # ======\nFAIL: test_x (mod.Class)\n------\nTraceback ... until the next ====== or ------\nRan
    # [^\n]* after the dashes: stray buffered stdout can be glued onto the separator
    for m in re.finditer(r"(?m)^={20,}\n(FAIL|ERROR): ([^\n]+)\n-{20,}[^\n]*\n(.*?)(?=^={20,}\n|^-{20,}\nRan |\Z)", region, re.S):
        yield m.group(2).strip(), m.group(1), m.group(3)


def _blocks_decorated(region: str):
    # pytest: "____ test_name ____" ; sympy: "____ sympy/x/tests/test_y.py:test_name ____"
    # SymPy pads its header to 80 columns, so a long name leaves as little as one "_"
    # pytest's frame separators ("_ _ _ _") are not headers
    heads = [
        m for m in re.finditer(r"(?m)^_+ (\S.*?) _+\s*$", region)
        if len(m.group(0).rstrip()) >= 30 and re.search(r"[^_\s]", m.group(1))
    ]
    # a name too long to pad (78+ characters): SymPy prints a full line of
    # underscores, then " path:test_name " on a line of its own
    heads += list(re.finditer(r"(?m)^_{30,}[ \t]*\n (\S+:\S+)[ \t]*$", region))
    heads.sort(key=lambda m: m.start())
    for i, m in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(region)
        body = region[m.end() : end]
        cut = re.search(r"(?m)^={5,}", body)
        yield m.group(1).strip(), None, body[: cut.start()] if cut else body


def failure_text(instance: dict, log_text: str, test_id: str) -> str:
    """The failure block of one test (empty if none found)."""
    region = test_region(log_text)
    parser = instance["log_parser"]
    if parser == "parse_log_django":
        name = test_id.split(" (")[0]
        for head, _, body in _blocks_django(region):
            if head == test_id or head.startswith(name + " ("):
                cls = test_id.split("(")[-1].rstrip(")")
                if cls in head or head == test_id:
                    return body
        return ""
    short = test_id.split("::")[-1] if "::" in test_id else test_id
    found = []
    for head, _, body in _blocks_decorated(region):
        h = head.split(":")[-1] if parser == "parse_log_sympy" else head
        if h == short or h.endswith("." + short) or h.split(".")[-1] == short:
            found.append(body)
    if found:
        return "\n".join(found)
    # pytest short summary line: FAILED path::test - message
    lines = [l for l in region.splitlines() if l.startswith(("FAILED ", "ERROR ")) and test_id in l]
    return "\n".join(lines)
