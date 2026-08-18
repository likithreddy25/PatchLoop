"""Offline test for PatchLoopAgent's tool-calling loop, mocking the OpenAI
client so this runs with zero API calls and zero cost. Same pattern as
test_agent.py in the FinSight repo: mock chat.completions.create, script a
realistic multi-turn trace, assert tool dispatch and message threading.

Scripts the trace against the real sample_repo fixture (via a real
LocalExecutor, not a mocked one) -- so this exercises the actual tool
dispatch and file/git operations, while only the LLM call itself is faked.

Run: pytest tests/test_agent_loop.py
"""
from __future__ import annotations

import json
import shutil
import subprocess
import types
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from agent.executor import LocalExecutor
from agent.loop import PatchLoopAgent

FIXTURE = Path(__file__).parent / "fixtures" / "sample_repo"

DIFF = """diff --git a/calc.py b/calc.py
index 0000000..1111111 100644
--- a/calc.py
+++ b/calc.py
@@ -1,6 +1,6 @@
 def add(a, b):
     \"\"\"Return the sum of a and b.\"\"\"
-    return a - b  # bug: should be a + b
+    return a + b


 def multiply(a, b):
"""


@pytest.fixture
def repo(tmp_path):
    dest = tmp_path / "sample_repo"
    shutil.copytree(FIXTURE, dest)
    subprocess.run(["git", "init", "-q"], cwd=dest, check=True)
    subprocess.run(["git", "config", "user.email", "test@test.com"], cwd=dest, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=dest, check=True)
    subprocess.run(["git", "add", "-A"], cwd=dest, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=dest, check=True)
    return LocalExecutor(str(dest))


@dataclass
class _FakeFunction:
    name: str
    arguments: str


@dataclass
class _FakeToolCall:
    id: str
    function: _FakeFunction


class _FakeMessage:
    def __init__(self, content=None, tool_calls=None):
        self.content = content
        self.tool_calls = tool_calls

    def model_dump(self, exclude_unset=True):
        d = {"role": "assistant", "content": self.content}
        if self.tool_calls:
            d["tool_calls"] = [
                {
                    "id": tc.id,
                    "type": "function",
                    "function": {"name": tc.function.name, "arguments": tc.function.arguments},
                }
                for tc in self.tool_calls
            ]
        return d


def _response(message: _FakeMessage):
    return types.SimpleNamespace(choices=[types.SimpleNamespace(message=message)])


def _tool_call(id_, name, args: dict):
    return _FakeToolCall(id_, _FakeFunction(name, json.dumps(args)))


def test_agent_finds_bug_patches_and_verifies(repo):
    turn1 = _response(_FakeMessage(tool_calls=[
        _tool_call("call_1", "search_codebase", {"pattern": "def add"}),
    ]))
    turn2 = _response(_FakeMessage(tool_calls=[
        _tool_call("call_2", "read_file", {"path": "calc.py"}),
    ]))
    turn3 = _response(_FakeMessage(tool_calls=[
        _tool_call("call_3", "apply_patch", {"diff": DIFF}),
    ]))
    turn4 = _response(_FakeMessage(tool_calls=[
        _tool_call("call_4", "run_tests", {"test_command": "python -m pytest test_calc.py -q"}),
    ]))
    turn5 = _response(_FakeMessage(
        content="Fixed: add() was subtracting instead of adding. Tests now pass.",
    ))

    fake_client = MagicMock()
    fake_client.chat.completions.create.side_effect = [turn1, turn2, turn3, turn4, turn5]

    agent = PatchLoopAgent(client=fake_client, executor=repo, model="gpt-5.6-luna", max_turns=10, workdir=".")
    result = agent.run("add() returns the wrong value for positive numbers.")

    assert [t.tool for t in result.trace] == [
        "search_codebase", "read_file", "apply_patch", "run_tests",
    ]
    assert result.patch_applied is True
    assert "[exit code 0]" in result.trace[-1].result
    assert result.answer == "Fixed: add() was subtracting instead of adding. Tests now pass."
    assert fake_client.chat.completions.create.call_count == 5

    # Message threading: each tool result message's tool_call_id must match
    # the preceding assistant turn's tool_call id, and content is real tool
    # output (not a mock).
    messages = fake_client.chat.completions.create.call_args_list[-1].kwargs["messages"]
    assert messages[0]["role"] == "system"
    assert messages[1] == {"role": "user", "content": "add() returns the wrong value for positive numbers."}
    assert messages[2]["role"] == "assistant"
    assert messages[3]["role"] == "tool"
    assert messages[3]["tool_call_id"] == "call_1"
    assert "calc.py" in messages[3]["content"]
    assert messages[5]["tool_call_id"] == "call_2"
    assert "def add" in messages[5]["content"]
    assert messages[7]["tool_call_id"] == "call_3"
    assert "Patch applied successfully" in messages[7]["content"]
    assert messages[9]["tool_call_id"] == "call_4"
    assert "[exit code 0]" in messages[9]["content"]


def test_agent_stops_immediately_when_no_tool_call_needed(repo):
    turn1 = _response(_FakeMessage(content="This issue description is too vague to act on."))
    fake_client = MagicMock()
    fake_client.chat.completions.create.side_effect = [turn1]

    agent = PatchLoopAgent(client=fake_client, executor=repo, max_turns=10, workdir=".")
    result = agent.run("fix the bug")

    assert result.answer == "This issue description is too vague to act on."
    assert result.trace == []
    assert result.patch_applied is False
    assert fake_client.chat.completions.create.call_count == 1


def test_agent_stops_at_max_turns(repo):
    # Every turn keeps calling a tool, never finishing -- should stop at max_turns.
    turn = _response(_FakeMessage(tool_calls=[
        _tool_call("call_x", "search_codebase", {"pattern": "def"}),
    ]))
    fake_client = MagicMock()
    fake_client.chat.completions.create.side_effect = [turn, turn, turn]

    agent = PatchLoopAgent(client=fake_client, executor=repo, max_turns=3, workdir=".")
    result = agent.run("issue")

    assert result.answer == "[max turns reached without a final answer]"
    assert len(result.trace) == 3
    assert fake_client.chat.completions.create.call_count == 3


def test_enabled_tools_restricts_tool_defs_sent_to_api(repo):
    turn = _response(_FakeMessage(content="done"))
    fake_client = MagicMock()
    fake_client.chat.completions.create.side_effect = [turn]

    agent = PatchLoopAgent(
        client=fake_client, executor=repo, workdir=".",
        enabled_tools={"apply_patch", "run_tests"},
    )
    agent.run("issue")

    sent_tools = fake_client.chat.completions.create.call_args.kwargs["tools"]
    sent_names = {t["function"]["name"] for t in sent_tools}
    assert sent_names == {"apply_patch", "run_tests"}


def test_disabled_tool_call_returns_error_without_crashing(repo):
    # Model hallucinates a call to a tool that isn't in enabled_tools --
    # the loop should report the error back, not raise.
    turn1 = _response(_FakeMessage(tool_calls=[
        _tool_call("call_1", "search_codebase", {"pattern": "def"}),
    ]))
    turn2 = _response(_FakeMessage(content="gave up"))
    fake_client = MagicMock()
    fake_client.chat.completions.create.side_effect = [turn1, turn2]

    agent = PatchLoopAgent(
        client=fake_client, executor=repo, workdir=".",
        enabled_tools={"apply_patch", "run_tests"},
    )
    result = agent.run("issue")

    assert len(result.trace) == 1
    assert "not available" in result.trace[0].result
    assert result.answer == "gave up"


def test_malformed_tool_call_json_does_not_crash_the_loop(repo):
    # Reproduces a real Phase 5 failure: the model emitted a tool call
    # whose arguments weren't valid JSON, which crashed the whole run
    # with an unhandled JSONDecodeError. Should now be fed back as a
    # tool error instead.
    bad_call = _FakeToolCall("call_1", _FakeFunction("search_codebase", '{"pattern": "def add"'))  # missing closing brace
    turn1 = _response(_FakeMessage(tool_calls=[bad_call]))
    turn2 = _response(_FakeMessage(content="retrying with valid JSON next time"))
    fake_client = MagicMock()
    fake_client.chat.completions.create.side_effect = [turn1, turn2]

    agent = PatchLoopAgent(client=fake_client, executor=repo, workdir=".", max_turns=5)
    result = agent.run("issue")

    assert result.answer == "retrying with valid JSON next time"
    assert len(result.trace) == 1
    assert "malformed JSON" in result.trace[0].result
    # messages is the same list object threaded through the whole loop, so
    # by inspection time it also holds turn2's final assistant append --
    # the tool-error message is the one before that.
    messages = fake_client.chat.completions.create.call_args.kwargs["messages"]
    assert messages[-2]["role"] == "tool"
    assert "not valid JSON" in messages[-2]["content"]


def test_extra_context_is_prepended_to_first_user_message(repo):
    turn = _response(_FakeMessage(content="done"))
    fake_client = MagicMock()
    fake_client.chat.completions.create.side_effect = [turn]

    agent = PatchLoopAgent(client=fake_client, executor=repo, workdir=".")
    agent.run("fix the bug", extra_context="=== calc.py ===\ndef add(a, b): ...")

    messages = fake_client.chat.completions.create.call_args.kwargs["messages"]
    assert messages[1]["role"] == "user"
    assert "=== calc.py ===" in messages[1]["content"]
    assert "fix the bug" in messages[1]["content"]
