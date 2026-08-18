"""Offline tests for the naive/targeted context builders (Phase 5's
experiments/) against the local fixture repo. No Docker, no network,
zero API cost.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

from agent import context_builder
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


def test_extract_candidate_tokens_pulls_backtick_and_identifier_spans():
    problem = "The `add` function in `calc.py` returns the wrong value for positive numbers."
    tokens = context_builder.extract_candidate_tokens(problem)
    assert "add" in tokens
    assert "calc" in tokens
    assert "py" in tokens
    # common English stopwords should be filtered out
    assert "the" not in [t.lower() for t in tokens]
    assert "for" not in [t.lower() for t in tokens]


def test_find_candidate_files_locates_calc_py(repo):
    problem = "The `add` function returns the wrong value."
    candidates = context_builder.find_candidate_files(repo, problem, workdir=".")
    assert "calc.py" in candidates
    # test_calc.py should be excluded by the test-file bias
    assert "test_calc.py" not in candidates


def test_build_naive_context_dumps_full_file(repo):
    problem = "The `add` function returns the wrong value."
    ctx = context_builder.build_naive_context(repo, problem, workdir=".")
    assert "calc.py" in ctx
    assert "full file" in ctx
    # full file means multiply() should be present too, not just add()
    assert "def multiply(a, b):" in ctx
    assert "def add(a, b):" in ctx


def test_build_targeted_context_dumps_snippets_not_full_file(repo):
    problem = "The `add` function returns the wrong value."
    # A tight context window on this tiny fixture, to distinguish "snippet
    # around the match" from "whole file" -- the fixture is only 7 lines,
    # so the default +/-5 window would span the entire file either way.
    ctx = context_builder.build_targeted_context(repo, problem, workdir=".", context_lines=1)
    assert "calc.py" in ctx
    assert "relevant snippets" in ctx
    assert "def add(a, b):" in ctx
    assert "def multiply(a, b):" not in ctx


def test_build_naive_context_empty_when_no_candidates(repo):
    ctx = context_builder.build_naive_context(repo, "xyz nonexistent qqq", workdir=".")
    assert ctx == ""


def test_build_targeted_context_respects_size_cap(repo):
    # Reproduces the real Phase 5 bug: a candidate token that matches many
    # scattered lines in a large file used to produce an unbounded pile of
    # snippet blocks (one instance hit 193K+ chars, another hit a live
    # OpenAI 429 "request too large"). A generic token here ("value",
    # not in the stopword list) matches on every line of a big synthetic
    # file -- build_targeted_context must cap it, not let it balloon.
    big_file = Path(repo.root) / "big.py"
    lines = [f"value_{i} = {i}  # some value here" for i in range(500)]
    big_file.write_text("\n".join(lines))
    subprocess.run(["git", "add", "-A"], cwd=repo.root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add big file"], cwd=repo.root, check=True)

    ctx = context_builder.build_targeted_context(
        repo, "Something is wrong with value_1 in big.py", workdir=".", max_chars_per_file=2000,
    )
    # one block per candidate file (top_k=2 default); each capped near
    # max_chars_per_file, so total should stay well under the old 193K+
    # blowup regardless of how many lines matched.
    assert len(ctx) < 2 * 2000 + 500  # small header/truncation-note overhead
    assert "truncated" in ctx


def test_merge_ranges():
    assert context_builder._merge_ranges([]) == []
    assert context_builder._merge_ranges([(1, 5), (3, 8)]) == [(1, 8)]
    assert context_builder._merge_ranges([(1, 5), (10, 15)]) == [(1, 5), (10, 15)]
    assert context_builder._merge_ranges([(5, 10), (1, 3)]) == [(1, 3), (5, 10)]
