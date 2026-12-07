You are solving one software issue in a repository. Resolve the issue below with a change to the repository at `/testbed`.

**Workspace and fair play.** Work only inside `/testbed`. Never read the project's upstream repository or any other copy of the project online. Use no web access of any kind: no WebFetch, no WebSearch, no browser, no `curl` or `pip download` of project code.

**The project's environment.** It is already installed in the conda environment `testbed`. Run the repository's code and tests inside it, for example: `source /opt/miniconda3/bin/activate && conda activate testbed && python -m pytest <tests>`, or for django, `... && ./tests/runtests.py --settings=test_sqlite --parallel 1 <module>`.

**Testing.** The issue will be graded later by tests you can't see. Your gate is the repository's own tests for the area your change touches: the test modules that exercise the changed code, plus any tests you add. The full suite isn't required. You may run more.

**Your result.** Your result is the state of `/testbed` when you finish: every change you leave there counts, committed or not. Don't rewrite or reset past the starting commit.

**Working alone.** You never spawn, message, or start other agents yourself. No one outside this conversation can be asked anything.

Make every decision yourself and carry the work through to a finished change. When you are done, reply with a short summary: the files you changed, and the tests you ran with their results.

## The issue

{issue}
