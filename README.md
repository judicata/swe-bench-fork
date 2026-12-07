# swebv-fork

A modified copy of 50 tasks from **SWE-bench Verified**, a benchmark for AI
coding agents. Upstream, each task is scored only as "resolved" or "not
resolved". This fork also reports:

- **Which hidden tests the fix passed, by kind of test.** Some hidden tests
  check what the task asks for; others check details the task never mentions.
  The fork counts these separately.
- **Whether the fix fixed the bugs the issue describes, and bugs next to
  them.** Extra tests check known bugs in the original code.
- **Whether the fix broke something else.** Extra tests check bugs that fixes
  are known to introduce, which the official tests don't catch.

Grading uses the unmodified official SWE-bench harness (the `swebench` Python
package, version 5.0.2) and the official Docker images.

## Two steps

1. **Run** a setup (an agent, model and prompt) on the tasks, or some of them.
   Its fixes are graded as the run finishes. Repeat for each setup you want to
   measure; rerunning a run adds tasks or retries failed ones.
2. **Compare** any set of runs on one page.

```sh
python3 run.py --run-id opus-single --setup single_agent --model anthropic/claude-opus-5-5 -n 4
python3 run.py --run-id sonnet-single --setup single_agent --model anthropic/claude-sonnet-5-5 -n 4
python3 compare.py opus-single sonnet-single     # -> runs/compare-opus-single-vs-sonnet-single.html
```

Run every command from this directory.

## What you need

- **Docker**, on Linux x86_64 ideally. The task images are x86_64 images from
  Docker Hub (`swebench/sweb.eval.x86_64.*`), downloaded as needed. Other
  machines (an Apple Silicon Mac, say) run them under emulation: it works, but
  much more slowly. On Docker Desktop, turn on "Use Rosetta for x86_64/amd64
  emulation".
- **A Docker Hub login** (`docker login`; a free account is enough). Without
  one, Docker Hub allows about 100 image downloads per 6 hours.
- **Disk space.** Images are 2–9 GB each. If Docker's disk can't hold all 50
  (Docker Desktop: Settings → Resources), run in groups with `-i` and remove
  images between groups (`docker image prune -a`).
- **Python 3.11 or newer**, with these packages:

  ```sh
  python3 -m venv .venv && . .venv/bin/activate
  pip install swebench==5.0.2 pyyaml jinja2 docker
  ```

- **[Harbor](https://docs.harborframework.com)** 0.28.0, which runs the agent
  inside each task's container: `uv tool install harbor==0.28.0` (if `harbor`
  is then not found, run `uv tool update-shell` and open a new terminal). Or
  pass `--harbor 'uvx --from harbor==0.28.0 harbor'` instead of installing.
- **The model's credentials** in the environment: `ANTHROPIC_API_KEY`, or
  `CLAUDE_CODE_OAUTH_TOKEN` for a Claude login.

## Step 1: run a setup on the tasks

```sh
python3 run.py --run-id <name> --setup <setup> --model <model> [-i <task> ...] [-n 4]
```

- `--run-id`: a name you choose. Everything for the run goes in
  `runs/<name>/`, and the name labels the run in comparisons.
- `--setup`: which agent and prompt to use; see
  [Writing your own setup](#writing-your-own-setup). `single_agent` is
  included: Claude Code working alone.
- `--model`: the model as Harbor names it, e.g. `anthropic/claude-opus-5-5`.
- `-i <task id>` (repeatable): run only these tasks, e.g.
  `-i django__django-16263`. The task ids are the folder names in `tasks/`.
  Without `-i`, all 50 run.
- `-n`: how many tasks are worked on at once.

What happens:

1. **The agent works on each task.** Harbor starts the task's Docker image,
   with the repository at `/testbed` at the commit just before the real fix.
   The agent gets the setup's prompt with the issue text, and nothing else: it
   never sees the hidden tests. By default it can reach only the model's API
   (`--network public` lifts that).
2. **Its change is saved.** When the agent stops, for any reason including a
   timeout, everything it changed in `/testbed` is saved as a patch.
3. **The patches are graded and scored**, in fresh containers, several per
   task. If any task didn't finish (e.g. the agent's installation timed out),
   `run.py` stops before grading and lists the tasks to run again.

What you get, in `runs/<name>/`:

| File | Contents |
|---|---|
| `solve/predictions.jsonl` | each task's patch, in the standard SWE-bench format |
| `solve/trials.jsonl` | per task: whether a patch was produced, tokens, cost, start and end times, and any error |
| `solve/jobs/` | Harbor's records: the agent's full transcript and logs for each task |
| `solve/tasks/` | the tasks as given to Harbor, including the exact prompt (`instruction.md`) |
| `results.json` | the scores |
| `report.html`, `summary.md` | a report on this run alone |
| `logs/` | the test output of every grading |

**Running again with the same `--run-id`** keeps what's there. Use it to add
tasks (`-i` with new ones) or to retry tasks that failed: each task's latest
finished attempt counts, and only tasks whose patch changed are graded again.

Other options:

| Option | Use |
|---|---|
| `--preds <file>` | grade patches you already have, instead of `--setup`: a SWE-bench predictions file, one JSON line per task: `{"instance_id": ..., "model_name_or_path": ..., "model_patch": "<diff>"}` |
| `--collect-only` | don't run the agent; collect and grade what Harbor already ran (e.g. after an interruption) |
| `--no-grade` | stop after collecting the patches |
| `--grade-anyway` | grade even if some tasks didn't finish (they count as failures) |
| `--harbor <command>` | where Harbor is, if not on your `PATH` |
| `--harbor-arg <arg>` | pass an extra option to `harbor run` (repeatable), e.g. `--harbor-arg=--agent-setup-timeout-multiplier=4` when the agent's installation times out under emulation |

## Step 2: compare runs

```sh
python3 compare.py <run> [<run> ...] [-o page.html] [--no-logs]
```

This re-scores each run and writes one page, with a column per run in the
order given (default: `runs/compare-<run>-vs-<run>.html`).
`sample-report.html` shows what the page looks like.

- Every number counts only **the tasks all the runs have**; the page says
  which tasks were left out, if any.
- It refuses runs graded under different versions of the tests
  (`fork_version` in `pins.yaml`).
- Each task's section links to the runs' test logs under `runs/`. `--no-logs`
  leaves those links out, e.g. for a page you'll share without the `runs/` folder.
- **Don't share the page publicly.** Test names and bug titles reveal what the
  hidden tests check.

## Writing your own setup

A setup is two files in `src/swebv_fork/harbor/setups/` (or anywhere, passing
`--setup path/to/name.toml`):

`name.toml`:

```toml
agent = "swebv_fork.harbor.agent:ClaudeCodeWithPatch"   # the Harbor agent to run
prompt = "name.md"                                        # beside this file

[agent_kwargs]          # options for the agent (Harbor's --ak key=value)
reasoning_effort = "medium"    # low, medium, high, xhigh or max
disallowed_tools = "WebFetch,WebSearch"

[limits]
timeout_sec = 28800     # per task
```

`name.md`: the prompt. `{issue}` is replaced by the task's issue text. Copy
`single_agent.md` as a start: it tells the agent where the code is, how to run
the project's tests in the container, and that its result is whatever it
leaves in `/testbed`.

The agent must save its change as a patch. `ClaudeCodeWithPatch`
(`src/swebv_fork/harbor/agent.py`) is Harbor's Claude Code agent with that
added. To use a different Harbor agent, subclass it the same way and wrap its
`run` with the same two calls.

To run a setup several times, give each run its own `--run-id` and compare
them.

## Reading the comparison

| Row | Meaning |
|---|---|
| Official resolved | the official SWE-bench score: the task's hidden tests all pass |
| Official resolved, repaired setup | the same, with three tasks' broken official test setups repaired |
| Task-aligned resolved | every official test that checks what the task asks for passes, and no existing test broke. Tasks with no such test (7 of 50) are left out |
| Introduced a regression | tasks where the fix broke something the extra tests check |
| Checks for what the task asks for | official hidden tests passed, among those that check what the task asks for |
| Checks for something else | official hidden tests passed, among those that check something the task doesn't ask for: an exact message, a name only the official fix uses, an extra feature, or something the task contradicts |
| Issue bugs: fixed / partly / not fixed | bugs the issue describes. **Fixed**: all the bug's extra tests pass. **Partly**: some do (each test is one case of the bug). **Not fixed**: none do |
| … backed / not backed by an official test | the same bugs, split by whether an official test checking the task catches the bug |
| Adjacent bugs | bugs next to the issue's that the issue doesn't describe; same three counts |
| Regressions introduced | how many distinct regressions the fixes introduced in total |

With 50 tasks, differences of a few tasks are usually noise.

Below the table, every task has a section comparing the runs: each verdict
above, the official tests each run failed, each bug and regression, and links
to the test output.

## How a fix is graded

Each fix is graded four times, each an ordinary SWE-bench harness run with
different tests:

| Pass | Tests | Answers |
|---|---|---|
| **A** | official, unchanged | the official score, identical to upstream SWE-bench |
| **R** | official, with broken setups repaired | the official score without those defects (differs for 3 tasks) |
| **B** | official, each labelled by what it checks | did the fix do what the task asks for |
| **C** | the fork's extra tests | did it fix the issue's bugs and the bugs next to them, and did it introduce regressions |

Each official hidden test is labelled (`categories.yaml`): **A** asked for;
**B** indirectly relevant (the same bug somewhere the task doesn't name);
**C** the official fix's own choice (an exact message, a new name); **D** extra
beyond the task; **E** wrong (contradicted by the task or the docs); **N**
unchanged existing test; **P** existing suite. "Checks for what the task asks
for" is A; "checks for something else" is B–E. Tests that check several things
are split into one test per label (`<test>__A`, `<test>__C`, …).

The extra tests cover 119 bugs in the original code (64 the issue describes,
55 adjacent; `bug_split.tsv`) and 51 regressions. Each was checked to fail on
the original code for the right reason (bugs) or to pass on it (regressions),
and tests that gave different results on identical repeats are ignored.

Test outcomes: `pass`, `fail` (an assertion failed), `error` (crashed before
its assertions), `skipped`, `missing` (not in the output at all: usually the
patch broke the test file's imports, timed out, or didn't apply). A task with
no patch, a patch that didn't apply, or no test results counts as a failure.

## Files

```
run.py, compare.py   the two steps
sample-report.html   an example comparison page (one run, made with --no-logs)
pins.yaml            fork_version and the swebench version
categories.yaml      the test labels and bug kinds
bug_split.tsv        each original bug: ISSUE, ADJACENT or UNCLEAR (counted as adjacent)
bug_links.tsv        each issue bug: whether an official test checking the task catches it
build/               every task's four gradings (tests and scripts), ready to run
tasks/<id>/          the issue text, image, test lists and labels, bug list, expected results
src/swebv_fork/      the code; harbor/ holds the agent wrapper and the setups
runs/                created by run.py
```
