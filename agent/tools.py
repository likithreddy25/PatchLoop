"""Tool implementations for the PatchLoop agent.

Each function takes an Executor (agent/executor.py) so the same logic runs
against a local fixture directory (offline tests) or a live Docker container
(sandbox/docker_executor.py) without change.
"""
from __future__ import annotations

from .executor import Executor

WORKDIR = "/testbed"  # SWE-bench containers check out the repo here


def read_file(executor: Executor, path: str, workdir: str = WORKDIR) -> str:
    result = executor.run(["cat", path], cwd=workdir)
    if result.exit_code != 0:
        return f"Error reading {path}: {result.output.strip()}"
    return result.output


def search_codebase(executor: Executor, pattern: str, path: str = ".", workdir: str = WORKDIR) -> str:
    result = executor.run(["grep", "-rn", "--include=*.py", "-e", pattern, path], cwd=workdir)
    if result.exit_code == 1:
        return "No matches found."
    if result.exit_code not in (0, 1):
        return f"Error searching: {result.output.strip()}"
    lines = result.output.splitlines()
    truncated = lines[:200]
    suffix = f"\n... ({len(lines) - 200} more matches truncated)" if len(lines) > 200 else ""
    return "\n".join(truncated) + suffix


def run_tests(executor: Executor, test_command: str, workdir: str = WORKDIR) -> str:
    result = executor.run(["bash", "-c", test_command], cwd=workdir)
    return f"[exit code {result.exit_code}]\n{result.output}"


def apply_patch(executor: Executor, diff: str, workdir: str = WORKDIR) -> str:
    result = executor.run(["git", "apply", "--verbose", "-"], cwd=workdir, input_text=diff)
    if result.exit_code != 0:
        return f"Patch failed to apply (exit {result.exit_code}):\n{result.output.strip()}"
    return f"Patch applied successfully.\n{result.output.strip()}"
