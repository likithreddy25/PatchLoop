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


def run_tests(executor: Executor, test_command: str, workdir: str = WORKDIR, max_output_chars: int = 8000) -> str:
    """Run a test command and return its output, capped in size.

    No cap here caused a real failure in Phase 5: without search/read
    tools to find a specific test file, the model ran an unscoped command
    (e.g. plain `pytest`) against a large test suite, producing hundreds
    of KB of output that stayed in the conversation on every later turn
    and blew a 200K-TPM rate limit on its own. Biased toward the tail --
    not the head -- because pytest/unittest's pass/fail summary and
    tracebacks are printed at the end; a head-only cap would show test
    collection noise and cut off the one thing that answers "did it pass".
    """
    result = executor.run(["bash", "-c", test_command], cwd=workdir)
    output = result.output
    if len(output) > max_output_chars:
        omitted = len(output) - max_output_chars
        output = f"... ({omitted} chars omitted) ...\n" + output[-max_output_chars:]
    return f"[exit code {result.exit_code}]\n{output}"


def apply_patch(executor: Executor, diff: str, workdir: str = WORKDIR) -> str:
    if diff.lstrip().startswith("*** Begin Patch"):
        return _apply_openai_format_patch(executor, diff, workdir)

    result = executor.run(["git", "apply", "--verbose", "-"], cwd=workdir, input_text=diff)
    if result.exit_code != 0:
        return f"Patch failed to apply (exit {result.exit_code}):\n{result.output.strip()}"
    return f"Patch applied successfully.\n{result.output.strip()}"


def _parse_openai_patch(diff: str) -> list[tuple[str, str, str, str]]:
    """Parse OpenAI's own `*** Begin Patch` pseudo-diff format (the
    convention their apply_patch/Codex CLI tool uses -- a real, documented
    format, not malformed output) into (action, path, before, after) edits.

    Unlike git's unified diff, hunks carry no line numbers -- each hunk's
    "-"/" " lines are matched against file content as a contiguous text
    block and replaced with the "+"/" " lines, similar to how git apply
    itself locates a hunk by its context lines rather than trusting offsets.
    """
    lines = diff.splitlines()
    if not lines or not lines[0].strip().startswith("*** Begin Patch"):
        raise ValueError("missing '*** Begin Patch' header")

    edits: list[tuple[str, str, str, str]] = []
    i, n = 1, len(lines)
    while i < n:
        line = lines[i]
        if line.strip() == "*** End Patch":
            break
        if line.startswith("*** Update File: "):
            path = line[len("*** Update File: "):].strip()
            i += 1
            before_lines: list[str] = []
            after_lines: list[str] = []
            while i < n and not lines[i].startswith("*** "):
                hunk_line = lines[i]
                if hunk_line.startswith("@@"):
                    pass  # hunk separator/context anchor -- not part of the text
                elif hunk_line.startswith("-"):
                    before_lines.append(hunk_line[1:])
                elif hunk_line.startswith("+"):
                    after_lines.append(hunk_line[1:])
                elif hunk_line.startswith(" ") or hunk_line == "":
                    content = hunk_line[1:] if hunk_line.startswith(" ") else ""
                    before_lines.append(content)
                    after_lines.append(content)
                else:
                    raise ValueError(f"unrecognized patch line in Update File {path}: {hunk_line!r}")
                i += 1
            edits.append(("update", path, "\n".join(before_lines), "\n".join(after_lines)))
            continue
        if line.startswith("*** Add File: "):
            path = line[len("*** Add File: "):].strip()
            i += 1
            content_lines: list[str] = []
            while i < n and not lines[i].startswith("*** "):
                add_line = lines[i]
                if add_line.startswith("+"):
                    content_lines.append(add_line[1:])
                elif add_line == "":
                    content_lines.append("")
                else:
                    raise ValueError(f"unrecognized patch line in Add File {path}: {add_line!r}")
                i += 1
            edits.append(("add", path, "", "\n".join(content_lines)))
            continue
        if line.startswith("*** Delete File: "):
            path = line[len("*** Delete File: "):].strip()
            edits.append(("delete", path, "", ""))
            i += 1
            continue
        if line.strip() == "":
            i += 1
            continue
        raise ValueError(f"unrecognized patch directive: {line!r}")

    if not edits:
        raise ValueError("no file edits found between '*** Begin Patch' and '*** End Patch'")
    return edits


def _apply_openai_format_patch(executor: Executor, diff: str, workdir: str) -> str:
    try:
        edits = _parse_openai_patch(diff)
    except ValueError as e:
        return f"Patch failed to apply: could not parse OpenAI patch format: {e}"

    applied = []
    for action, path, before, after in edits:
        if action == "update":
            current = executor.run(["cat", path], cwd=workdir)
            if current.exit_code != 0:
                return f"Patch failed to apply: could not read {path}: {current.output.strip()}"
            content = current.output
            match_count = content.count(before)
            if match_count == 0:
                return f"Patch failed to apply: context block not found in {path}:\n{before[:300]}"
            if match_count > 1:
                return f"Patch failed to apply: context block in {path} matches {match_count} times (ambiguous):\n{before[:300]}"
            new_content = content.replace(before, after, 1)
            write_result = executor.run(["tee", path], cwd=workdir, input_text=new_content)
            if write_result.exit_code != 0:
                return f"Patch failed to apply: could not write {path}: {write_result.output.strip()}"
            applied.append(f"updated {path}")
        elif action == "add":
            write_result = executor.run(["tee", path], cwd=workdir, input_text=after)
            if write_result.exit_code != 0:
                return f"Patch failed to apply: could not create {path}: {write_result.output.strip()}"
            applied.append(f"created {path}")
        elif action == "delete":
            rm_result = executor.run(["rm", path], cwd=workdir)
            if rm_result.exit_code != 0:
                return f"Patch failed to apply: could not delete {path}: {rm_result.output.strip()}"
            applied.append(f"deleted {path}")

    return "Patch applied successfully.\n" + "\n".join(applied)
