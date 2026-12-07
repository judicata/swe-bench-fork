"""Harbor agents that also save the agent's change as a patch.

Harbor runs an agent in the task's container but keeps no record of its code
change. These wrappers run a Harbor agent unchanged, then save
``git diff <starting commit>`` of /testbed to /logs/agent/patch.diff, which
Harbor copies to ``<trial dir>/agent/patch.diff``. The diff covers everything
the agent left in /testbed, committed or not, new files included (files the
repository's .gitignore excludes are not). The save runs in a ``finally``, so
an agent that times out still has its partial work captured.

This module is imported by Harbor, in Harbor's own Python environment: it must
import nothing from the rest of the fork.

    harbor run -p <tasks> -a swebv_fork.harbor.agent:ClaudeCodeWithPatch ...
"""

from __future__ import annotations

import asyncio

from harbor.agents.installed.claude_code import ClaudeCode

REPO = "/testbed"
PATCH = "/logs/agent/patch.diff"
START = "/logs/agent/start_commit"
GIT = f"git -c safe.directory={REPO} -C {REPO}"


async def _start_commit(environment) -> str:
    """The commit /testbed starts from; recorded before the agent runs."""
    r = await environment.exec(
        f"{GIT} rev-parse HEAD | tee {START} && {GIT} status --porcelain | head -5 >&2",
        timeout_sec=120,
        user="root",
    )
    commit = (r.stdout or "").strip().splitlines()[-1] if r.return_code == 0 and r.stdout else ""
    if not commit:
        raise RuntimeError(f"could not read the starting commit of {REPO}: {r.stderr or r.stdout}")
    return commit


async def _save_patch(environment, start: str) -> None:
    """Everything that differs from the starting commit: staged into a
    throwaway index so the repository's own index is left as the agent left it."""
    cmd = (
        f"export GIT_INDEX_FILE=/tmp/swebv_patch_index && rm -f $GIT_INDEX_FILE && "
        f"{GIT} read-tree {start} && {GIT} add -A && "
        f"{GIT} diff --cached --no-color --binary {start} > {PATCH}; "
        f"rc=$?; rm -f $GIT_INDEX_FILE; exit $rc"
    )
    r = await environment.exec(cmd, timeout_sec=300, user="root")
    if r.return_code != 0:
        # leave a marker, so an empty or missing patch is never mistaken for "no change"
        await environment.exec(
            f"echo 'patch capture failed (exit {r.return_code})' > /logs/agent/patch.error",
            timeout_sec=60, user="root",
        )


class ClaudeCodeWithPatch(ClaudeCode):
    """Harbor's Claude Code agent, plus the patch of what it changed."""

    async def run(self, instruction, environment, context) -> None:
        start = await _start_commit(environment)
        try:
            await super().run(instruction, environment, context)
        finally:
            # shielded: Harbor cancels run() on timeout, and the patch must still be saved
            await asyncio.shield(_save_patch(environment, start))
