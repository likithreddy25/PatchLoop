"""Offline tests for the Phase 8 batch runner's sampling and failure
categorization. No API calls, no Docker, no dataset download.
"""
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "phase8_run_batch", Path(__file__).resolve().parents[1] / "eval" / "phase8" / "run_batch.py"
)
run_batch = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(run_batch)


def make_record(**overrides):
    record = {
        "final_diff": "diff --git a/pkg/mod.py b/pkg/mod.py\n@@\n-a\n+b\n",
        "gold_files": ["pkg/mod.py"],
        "tools_used": ["search_codebase", "apply_patch"],
        "n_model_turns": 5,
    }
    record.update(overrides)
    return record


def test_sample_is_reproducible_and_seed_dependent():
    ids = [f"repo__repo-{i}" for i in range(300)]
    assert run_batch.sample_instance_ids(ids, 50, 7) == run_batch.sample_instance_ids(list(reversed(ids)), 50, 7)
    assert run_batch.sample_instance_ids(ids, 50, 7) != run_batch.sample_instance_ids(ids, 50, 8)
    sample = run_batch.sample_instance_ids(ids, 50, 7)
    assert len(set(sample)) == 50 and set(sample) <= set(ids)


@pytest.mark.parametrize("record,expected", [
    (make_record(), "incomplete_or_incorrect_fix"),
    (make_record(gold_files=["pkg/other.py"]), "wrong_file_located"),
    (make_record(final_diff="", tools_used=["search_codebase", "apply_patch"]), "patch_failed_to_apply"),
    (make_record(final_diff="", tools_used=["search_codebase", "read_file"]), "no_patch_produced"),
    (make_record(n_model_turns=15), "ran_out_of_turns"),
    ({"error": "APIError: boom"}, "infra_or_api_error"),
])
def test_categorize_failure(record, expected):
    assert run_batch.categorize_failure(record) == expected


def test_turn_exhaustion_counts_model_turns_not_tool_calls():
    """eval/phase4 compared len(trace) against max_turns, so an instance
    that stopped voluntarily after many tool calls was mislabelled.
    """
    record = make_record(
        n_model_turns=9,
        tools_used=["search_codebase"] * 20 + ["apply_patch"],
    )
    assert run_batch.categorize_failure(record) == "incomplete_or_incorrect_fix"
