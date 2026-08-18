"""Offline tests for the tool implementations (agent/tools.py) against a
local fixture repo, via LocalExecutor. No Docker, no network, zero API cost.

Note: tools default to workdir="/testbed" (the SWE-bench container
convention) -- against LocalExecutor that absolute path would replace the
executor's root entirely (pathlib joins an absolute RHS by discarding the
LHS), so every call here passes workdir="." explicitly.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

from agent import tools
from agent.executor import LocalExecutor

FIXTURE = Path(__file__).parent / "fixtures" / "sample_repo"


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


def test_read_file(repo):
    content = tools.read_file(repo, "calc.py", workdir=".")
    assert "def add(a, b):" in content
    assert "return a - b" in content


def test_read_file_missing(repo):
    result = tools.read_file(repo, "nonexistent.py", workdir=".")
    assert "Error reading" in result


def test_search_codebase_finds_match(repo):
    result = tools.search_codebase(repo, "def add", workdir=".")
    assert "calc.py" in result
    assert "def add" in result


def test_search_codebase_no_match(repo):
    result = tools.search_codebase(repo, "nonexistent_symbol_xyz", workdir=".")
    assert result == "No matches found."


def test_run_tests_fails_on_buggy_code(repo):
    result = tools.run_tests(repo, "python -m pytest test_calc.py -q", workdir=".")
    assert "[exit code 1]" in result
    assert "test_add" in result


def test_run_tests_caps_huge_output_favoring_the_tail(repo):
    # Reproduces the real Phase 5 failure: an unscoped/verbose test command
    # can produce huge output that, left uncapped, balloons every later
    # turn's prompt (one instance hit a live 385K-token rate-limit error).
    # HEAD_ONLY_MARKER appears once, far from the end (padded by unrelated
    # filler), so a tail-biased cap must drop it while keeping the result.
    cmd = "python -c \"print('HEAD_ONLY_MARKER'); print('.' * 5000); print('TAIL_MARKER_RESULT')\""
    result = tools.run_tests(repo, cmd, workdir=".", max_output_chars=200)
    assert len(result) < 400  # capped, not the ~5KB of uncapped output
    assert "chars omitted" in result
    assert "TAIL_MARKER_RESULT" in result  # tail (the actual result) survives
    assert "HEAD_ONLY_MARKER" not in result  # head noise is what gets dropped


def test_apply_patch_fixes_bug_and_tests_pass(repo):
    diff = """diff --git a/calc.py b/calc.py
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
    result = tools.apply_patch(repo, diff, workdir=".")
    assert "Patch applied successfully" in result

    content = tools.read_file(repo, "calc.py", workdir=".")
    assert "return a + b" in content

    test_result = tools.run_tests(repo, "python -m pytest test_calc.py -q", workdir=".")
    assert "[exit code 0]" in test_result


def test_apply_patch_rejects_bad_diff(repo):
    result = tools.apply_patch(repo, "this is not a valid diff", workdir=".")
    assert "Patch failed to apply" in result


def test_apply_patch_openai_format_update(repo):
    diff = """*** Begin Patch
*** Update File: calc.py
@@
-def add(a, b):
-    \"\"\"Return the sum of a and b.\"\"\"
-    return a - b  # bug: should be a + b
+def add(a, b):
+    \"\"\"Return the sum of a and b.\"\"\"
+    return a + b
*** End Patch"""
    result = tools.apply_patch(repo, diff, workdir=".")
    assert "Patch applied successfully" in result

    content = tools.read_file(repo, "calc.py", workdir=".")
    assert "return a + b" in content

    test_result = tools.run_tests(repo, "python -m pytest test_calc.py -q", workdir=".")
    assert "[exit code 0]" in test_result


def test_apply_patch_openai_format_pure_deletion(repo):
    # Exact shape the model produced in the real Phase 3 run against
    # django__django-15061 (eval/phase3/RESULTS.md): a hunk with only "-"
    # lines plus one trailing context line, no "+" lines at all.
    diff = """*** Begin Patch
*** Update File: calc.py
@@
-def add(a, b):
-    \"\"\"Return the sum of a and b.\"\"\"
-    return a - b  # bug: should be a + b
-
-
 def multiply(a, b):
*** End Patch"""
    result = tools.apply_patch(repo, diff, workdir=".")
    assert "Patch applied successfully" in result

    content = tools.read_file(repo, "calc.py", workdir=".")
    assert "def add" not in content
    assert "def multiply(a, b):" in content


def test_apply_patch_openai_format_add_file(repo):
    diff = """*** Begin Patch
*** Add File: newmod.py
+def greet():
+    return "hi"
*** End Patch"""
    result = tools.apply_patch(repo, diff, workdir=".")
    assert "Patch applied successfully" in result

    content = tools.read_file(repo, "newmod.py", workdir=".")
    assert 'return "hi"' in content


def test_apply_patch_openai_format_delete_file(repo):
    diff = """*** Begin Patch
*** Delete File: test_calc.py
*** End Patch"""
    result = tools.apply_patch(repo, diff, workdir=".")
    assert "Patch applied successfully" in result

    content = tools.read_file(repo, "test_calc.py", workdir=".")
    assert "Error reading" in content


def test_apply_patch_openai_format_context_not_found(repo):
    diff = """*** Begin Patch
*** Update File: calc.py
@@
-this text does not appear in the file
+replacement
*** End Patch"""
    result = tools.apply_patch(repo, diff, workdir=".")
    assert "Patch failed to apply" in result
    assert "context block not found" in result
