"""Executor: a common command-running interface backed by either a local
directory (offline tests) or a Docker container (real SWE-bench instances).

Tools in agent/tools.py are written against this interface, so the same tool
logic runs against a plain host directory in tests/test_tools.py and against
an instance's live container in sandbox/docker_executor.py.
"""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass
class ExecResult:
    exit_code: int
    output: str


class Executor(Protocol):
    def run(self, cmd: list[str], cwd: str | None = None, input_text: str | None = None) -> ExecResult: ...


class LocalExecutor:
    """Runs commands against a plain host directory. Used for offline unit tests."""

    def __init__(self, root: str):
        self.root = root

    def run(self, cmd: list[str], cwd: str | None = None, input_text: str | None = None) -> ExecResult:
        work_dir = str(Path(self.root) / cwd) if cwd else self.root
        result = subprocess.run(
            cmd,
            cwd=work_dir,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=60,
        )
        return ExecResult(result.returncode, result.stdout + result.stderr)
