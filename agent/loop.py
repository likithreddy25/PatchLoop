"""PatchLoop agent: a manual multi-turn tool-calling loop over an
Executor-backed codebase (agent/executor.py, agent/tools.py), using the
OpenAI chat.completions tool-calling format.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from openai import APIConnectionError, InternalServerError, RateLimitError

from . import tools
from .executor import Executor

RETRYABLE_ERRORS = (RateLimitError, APIConnectionError, InternalServerError)

TOOL_DEFS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": (
                "Read the full contents of a file in the repository. Use this to "
                "inspect a file you've located via search_codebase or that the "
                "issue references directly."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Path relative to the repo root, e.g. src/foo.py"},
                },
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_codebase",
            "description": (
                "Search the repository for a regex pattern using grep. Use this "
                "to locate the file(s) and line(s) relevant to the issue before "
                "reading them in full."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex pattern to search for"},
                    "path": {"type": "string", "description": "Directory or file to restrict the search to (default: repo root)"},
                },
                "required": ["pattern"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "run_tests",
            "description": (
                "Run a test command inside the repository's environment and "
                "return its output and exit code. Use this to check whether your "
                "patch fixes the failing tests without breaking others."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "test_command": {"type": "string", "description": "Shell command to run, e.g. 'pytest testing/test_foo.py -q'"},
                },
                "required": ["test_command"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "apply_patch",
            "description": (
                "Apply a unified diff (git patch format, as produced by `git "
                "diff`) to the repository. Use this once you've identified the fix."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "diff": {"type": "string", "description": "A unified diff in git patch format"},
                },
                "required": ["diff"],
            },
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

# Used by the naive/targeted context strategies (experiments/), which seed
# the codebase content up front instead of giving the agent search/read
# tools -- see agent/context_builder.py.
SYSTEM_PROMPT_NO_EXPLORATION = (
    "You are a coding agent fixing a real GitHub issue in a Python repository. "
    "Relevant code from the repository has already been included below the "
    "issue description -- you do not have tools to search or read other files, "
    "so work from what's given. Once you've identified the fix, use apply_patch "
    "with a unified diff. Use run_tests to verify your fix against the failing "
    "tests, and iterate if they still fail. When you are confident the issue is "
    "resolved, reply with a final summary and no further tool calls."
)


@dataclass
class ToolCallTrace:
    tool: str
    input: dict
    result: str


@dataclass
class TurnUsage:
    prompt_tokens: int
    completion_tokens: int


@dataclass
class AgentResult:
    answer: str
    trace: list[ToolCallTrace] = field(default_factory=list)
    patch_applied: bool = False
    messages: list[dict] = field(default_factory=list)
    usage: list[TurnUsage] = field(default_factory=list)


class PatchLoopAgent:
    def __init__(
        self,
        client,
        executor: Executor,
        model: str = "gpt-5.6-luna",
        max_turns: int = 20,
        workdir: str = tools.WORKDIR,
        max_completion_tokens: int = 4096,
        reasoning_effort: str | None = "none",
        enabled_tools: set[str] | None = None,
        system_prompt: str = SYSTEM_PROMPT,
    ):
        self.client = client
        self.executor = executor
        self.model = model
        self.max_turns = max_turns
        self.workdir = workdir
        self.max_completion_tokens = max_completion_tokens
        # gpt-5.6-luna (and other reasoning-capable models) reject function
        # tools on /v1/chat/completions unless reasoning_effort is "none" --
        # confirmed against the live API, not guessed. Set to None to omit
        # the param entirely for models that don't support/need it.
        self.reasoning_effort = reasoning_effort
        # None = all four tools (the default, "iterative" strategy). A
        # narrower set is how the naive/targeted context strategies in
        # experiments/ force the agent to work from pre-seeded context
        # instead of exploring -- see agent/context_builder.py.
        self.enabled_tools = enabled_tools
        self.system_prompt = system_prompt
        self.tool_defs = (
            TOOL_DEFS if enabled_tools is None
            else [t for t in TOOL_DEFS if t["function"]["name"] in enabled_tools]
        )

    def _create_with_retry(self, kwargs: dict, max_retries: int = 5):
        """Retry transient API failures (rate limits, connection errors,
        5xx) with exponential backoff. Batch runs (eval/phase4/) hit real
        rate limits in practice -- this isn't speculative hardening.
        """
        for attempt in range(max_retries + 1):
            try:
                return self.client.chat.completions.create(**kwargs)
            except RETRYABLE_ERRORS:
                if attempt == max_retries:
                    raise
                time.sleep(min(2 ** attempt, 30))

    def _dispatch(self, name: str, tool_input: dict) -> str:
        if self.enabled_tools is not None and name not in self.enabled_tools:
            return f"Error: the '{name}' tool is not available in this configuration."
        if name == "read_file":
            return tools.read_file(self.executor, tool_input["path"], workdir=self.workdir)
        if name == "search_codebase":
            return tools.search_codebase(self.executor, tool_input["pattern"], tool_input.get("path", "."), workdir=self.workdir)
        if name == "run_tests":
            return tools.run_tests(self.executor, tool_input["test_command"], workdir=self.workdir)
        if name == "apply_patch":
            return tools.apply_patch(self.executor, tool_input["diff"], workdir=self.workdir)
        return f"Error: unknown tool '{name}'."

    def run(self, problem_statement: str, extra_context: str = "") -> AgentResult:
        user_content = f"{extra_context}\n\n{problem_statement}" if extra_context else problem_statement
        messages = [
            {"role": "system", "content": self.system_prompt},
            {"role": "user", "content": user_content},
        ]
        trace: list[ToolCallTrace] = []
        usage: list[TurnUsage] = []
        patch_applied = False

        for _ in range(self.max_turns):
            kwargs = dict(
                model=self.model,
                tools=self.tool_defs,
                messages=messages,
                max_completion_tokens=self.max_completion_tokens,
            )
            if self.reasoning_effort is not None:
                kwargs["reasoning_effort"] = self.reasoning_effort
            response = self._create_with_retry(kwargs)
            if getattr(response, "usage", None) is not None:
                usage.append(TurnUsage(
                    prompt_tokens=response.usage.prompt_tokens,
                    completion_tokens=response.usage.completion_tokens,
                ))
            message = response.choices[0].message
            messages.append(message.model_dump(exclude_unset=True))

            if not message.tool_calls:
                return AgentResult(
                    answer=message.content or "",
                    trace=trace,
                    patch_applied=patch_applied,
                    messages=messages,
                    usage=usage,
                )

            for tool_call in message.tool_calls:
                name = tool_call.function.name
                try:
                    tool_input = json.loads(tool_call.function.arguments)
                except json.JSONDecodeError as e:
                    # Observed for real in Phase 5 (a huge pre-seeded
                    # context led to a malformed tool call): feed the
                    # error back so the model can retry with valid JSON,
                    # instead of crashing the whole run.
                    trace.append(ToolCallTrace(tool=name, input={}, result=f"Error: malformed JSON arguments: {e}"))
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call.id,
                        "content": f"Error: your arguments for '{name}' were not valid JSON ({e}). Retry with valid JSON.",
                    })
                    continue
                result = self._dispatch(name, tool_input)
                trace.append(ToolCallTrace(tool=name, input=tool_input, result=result))
                if name == "apply_patch" and result.startswith("Patch applied successfully"):
                    patch_applied = True
                messages.append({
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "content": result,
                })

        return AgentResult(
            answer="[max turns reached without a final answer]",
            trace=trace,
            patch_applied=patch_applied,
            messages=messages,
            usage=usage,
        )
