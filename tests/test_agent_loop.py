"""Offline test for PatchLoopAgent's tool-calling loop, mocking the Anthropic
client so this runs with zero API calls and zero cost.

Scripts a realistic multi-turn trace against the real sample_repo fixture
(via a real LocalExecutor, not a mocked one) -- so this exercises the actual
tool dispatch and file/git operations, while only the LLM call itself is
faked. Verifies tool call order, message threading (assistant content and
tool_result blocks match tool_use_id), and that the loop stops on the first
tool-call-free response.

Run: pytest tests/test_agent_loop.py
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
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


def _tool_use_block(id_, name, input_):
    return SimpleNamespace(type="tool_use", id=id_, name=name, input=input_)


def _text_block(text):
    return SimpleNamespace(type="text", text=text)


def _response(content):
    return SimpleNamespace(content=content, stop_reason="tool_use" if any(
        getattr(b, "type", None) == "tool_use" for b in content
    ) else "end_turn")


def test_agent_finds_bug_patches_and_verifies(repo):
    turn1 = _response([
        _text_block("Let me look for the add function."),
        _tool_use_block("call_1", "search_codebase", {"pattern": "def add"}),
    ])
    turn2 = _response([
        _tool_use_block("call_2", "read_file", {"path": "calc.py"}),
    ])
    turn3 = _response([
        _tool_use_block("call_3", "apply_patch", {"diff": DIFF}),
    ])
    turn4 = _response([
        _tool_use_block("call_4", "run_tests", {"test_command": "python -m pytest test_calc.py -q"}),
    ])
    turn5 = _response([
        _text_block("Fixed: add() was subtracting instead of adding. Tests now pass."),
    ])

    fake_client = MagicMock()
    fake_client.messages.create.side_effect = [turn1, turn2, turn3, turn4, turn5]

    agent = PatchLoopAgent(client=fake_client, executor=repo, model="claude-haiku-4-5", max_turns=10, workdir=".")
    result = agent.run("add() returns the wrong value for positive numbers.")

    assert [t.tool for t in result.trace] == [
        "search_codebase", "read_file", "apply_patch", "run_tests",
    ]
    assert result.patch_applied is True
    assert "[exit code 0]" in result.trace[-1].result
    assert result.answer == "Fixed: add() was subtracting instead of adding. Tests now pass."
    assert fake_client.messages.create.call_count == 5

    # Message threading: each tool_result's tool_use_id must match the
    # preceding assistant turn's tool_use block id, in a single user message.
    messages = fake_client.messages.create.call_args_list[-1].kwargs["messages"]
    assert messages[0] == {"role": "user", "content": "add() returns the wrong value for positive numbers."}
    # turn1 (assistant) -> tool_result for call_1 (user) -> turn2 (assistant) -> ...
    assert messages[1]["role"] == "assistant"
    assert messages[2]["content"][0]["tool_use_id"] == "call_1"
    assert messages[4]["content"][0]["tool_use_id"] == "call_2"
    assert messages[6]["content"][0]["tool_use_id"] == "call_3"
    assert messages[8]["content"][0]["tool_use_id"] == "call_4"


def test_agent_stops_immediately_when_no_tool_call_needed(repo):
    turn1 = _response([_text_block("This issue description is too vague to act on.")])
    fake_client = MagicMock()
    fake_client.messages.create.side_effect = [turn1]

    agent = PatchLoopAgent(client=fake_client, executor=repo, max_turns=10)
    result = agent.run("fix the bug")

    assert result.answer == "This issue description is too vague to act on."
    assert result.trace == []
    assert result.patch_applied is False
    assert fake_client.messages.create.call_count == 1


def test_agent_stops_at_max_turns(repo):
    # Every turn keeps calling a tool, never finishing -- should stop at max_turns.
    turn = _response([_tool_use_block("call_x", "search_codebase", {"pattern": "def"})])
    fake_client = MagicMock()
    fake_client.messages.create.side_effect = [turn, turn, turn]

    agent = PatchLoopAgent(client=fake_client, executor=repo, max_turns=3, workdir=".")
    result = agent.run("issue")

    assert result.answer == "[max turns reached without a final answer]"
    assert len(result.trace) == 3
    assert fake_client.messages.create.call_count == 3
