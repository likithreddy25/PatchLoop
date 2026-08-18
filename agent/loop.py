"""PatchLoop agent: a manual multi-turn tool-calling loop over an
Executor-backed codebase (agent/executor.py, agent/tools.py).

Loop: call the model -> if it asks for tools, dispatch them and thread the
results back -> repeat until the model responds with text and no tool calls,
or max_turns is hit.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import tools
from .executor import Executor

TOOL_DEFS = [
    {
        "name": "read_file",
        "description": (
            "Read the full contents of a file in the repository. Use this to "
            "inspect a file you've located via search_codebase or that the "
            "issue references directly."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path relative to the repo root, e.g. src/foo.py"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "search_codebase",
        "description": (
            "Search the repository for a regex pattern using grep. Use this "
            "to locate the file(s) and line(s) relevant to the issue before "
            "reading them in full."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "pattern": {"type": "string", "description": "Regex pattern to search for"},
                "path": {"type": "string", "description": "Directory or file to restrict the search to (default: repo root)"},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "run_tests",
        "description": (
            "Run a test command inside the repository's environment and "
            "return its output and exit code. Use this to check whether your "
            "patch fixes the failing tests without breaking others."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "test_command": {"type": "string", "description": "Shell command to run, e.g. 'pytest testing/test_foo.py -q'"},
            },
            "required": ["test_command"],
        },
    },
    {
        "name": "apply_patch",
        "description": (
            "Apply a unified diff (git patch format, as produced by `git "
            "diff`) to the repository. Use this once you've identified the fix."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "diff": {"type": "string", "description": "A unified diff in git patch format"},
            },
            "required": ["diff"],
        },
    },
]

SYSTEM_PROMPT = (
    "You are a coding agent fixing a real GitHub issue in a Python repository. "
    "Explore the codebase with search_codebase and read_file before making "
    "changes -- do not guess at file contents. Once you've identified the fix, "
    "use apply_patch with a unified diff. Use run_tests to verify your fix "
    "against the failing tests, and iterate if they still fail. When you are "
    "confident the issue is resolved, reply with a final summary and no "
    "further tool calls."
)


@dataclass
class ToolCallTrace:
    tool: str
    input: dict
    result: str


@dataclass
class AgentResult:
    answer: str
    trace: list[ToolCallTrace] = field(default_factory=list)
    patch_applied: bool = False


class PatchLoopAgent:
    def __init__(
        self,
        client,
        executor: Executor,
        model: str = "claude-haiku-4-5",
        max_turns: int = 20,
        workdir: str = tools.WORKDIR,
    ):
        self.client = client
        self.executor = executor
        self.model = model
        self.max_turns = max_turns
        self.workdir = workdir

    def _dispatch(self, name: str, tool_input: dict) -> str:
        if name == "read_file":
            return tools.read_file(self.executor, tool_input["path"], workdir=self.workdir)
        if name == "search_codebase":
            return tools.search_codebase(self.executor, tool_input["pattern"], tool_input.get("path", "."), workdir=self.workdir)
        if name == "run_tests":
            return tools.run_tests(self.executor, tool_input["test_command"], workdir=self.workdir)
        if name == "apply_patch":
            return tools.apply_patch(self.executor, tool_input["diff"], workdir=self.workdir)
        raise ValueError(f"unknown tool {name}")

    def run(self, problem_statement: str) -> AgentResult:
        messages = [{"role": "user", "content": problem_statement}]
        trace: list[ToolCallTrace] = []
        patch_applied = False

        for _ in range(self.max_turns):
            response = self.client.messages.create(
                model=self.model,
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                tools=TOOL_DEFS,
                messages=messages,
            )
            messages.append({"role": "assistant", "content": response.content})

            tool_use_blocks = [b for b in response.content if b.type == "tool_use"]
            if not tool_use_blocks:
                text = next((b.text for b in response.content if b.type == "text"), "")
                return AgentResult(answer=text, trace=trace, patch_applied=patch_applied)

            tool_results = []
            for block in tool_use_blocks:
                result = self._dispatch(block.name, block.input)
                trace.append(ToolCallTrace(tool=block.name, input=block.input, result=result))
                if block.name == "apply_patch" and result.startswith("Patch applied successfully"):
                    patch_applied = True
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": result,
                })
            messages.append({"role": "user", "content": tool_results})

        return AgentResult(
            answer="[max turns reached without a final answer]",
            trace=trace,
            patch_applied=patch_applied,
        )
