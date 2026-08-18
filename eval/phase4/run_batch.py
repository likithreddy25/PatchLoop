"""Phase 4: run PatchLoopAgent against a small batch of real SWE-bench Lite
instances, score them all with the official swebench harness, and produce
a per-instance breakdown (resolved/unresolved, cost, tool calls) plus a
heuristic first-pass failure categorization for unresolved instances.

Usage:
    python eval/phase4/run_batch.py <instance_id> [<instance_id> ...]
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

from datasets import load_dataset
from dotenv import load_dotenv
from openai import OpenAI

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agent.loop import PatchLoopAgent  # noqa: E402
from sandbox.docker_executor import DockerExecutor  # noqa: E402

DATASET = "SWE-bench/SWE-bench_Lite"
MODEL = "gpt-5.6-luna"
WORKDIR = "/testbed"
OUT_DIR = Path(__file__).parent
RUN_ID = "phase4_batch"

# Confirmed 2026-08-18 via OpenAI's own developer docs
# (developers.openai.com/api/docs/models/gpt-5.6-luna), cross-checked
# against OpenRouter -- not estimated.
PRICE_PER_1M_INPUT = 0.20
PRICE_PER_1M_OUTPUT = 1.20


def gold_patch_files(patch_text: str) -> set[str]:
    return set(re.findall(r"^diff --git a/(\S+) b/\S+", patch_text, re.MULTILINE))


def diff_touched_files(diff_text: str) -> set[str]:
    return set(re.findall(r"^diff --git a/(\S+) b/\S+", diff_text, re.MULTILINE))


def categorize_failure(diff_text: str, gold_files: set[str], result, max_turns: int) -> str:
    """Heuristic first pass only -- see eval/phase4/RESULTS.md for the
    manual review that confirms or corrects each of these labels.
    """
    if not diff_text.strip():
        return "no_patch_produced"
    if len(result.trace) >= max_turns:
        return "ran_out_of_turns"
    touched = diff_touched_files(diff_text)
    if gold_files and not (touched & gold_files):
        return "wrong_file_located"
    return "incomplete_or_incorrect_fix"


def run_one(client, row: dict) -> dict:
    instance_id = row["instance_id"]
    executor = DockerExecutor(
        image=row["image"],
        name=f"patchloop-phase4-{instance_id.lower().replace('_', '-')}",
    )
    started = time.time()
    with executor:
        agent = PatchLoopAgent(client=client, executor=executor, model=MODEL, workdir=WORKDIR, max_turns=15)
        result = agent.run(row["problem_statement"])
        final_diff = executor.run(["git", "diff"], cwd=WORKDIR).output
    elapsed = time.time() - started

    total_prompt = sum(u.prompt_tokens for u in result.usage)
    total_completion = sum(u.completion_tokens for u in result.usage)
    cost = (total_prompt / 1_000_000) * PRICE_PER_1M_INPUT + (total_completion / 1_000_000) * PRICE_PER_1M_OUTPUT
    gold_files = gold_patch_files(row["patch"])
    category = categorize_failure(final_diff, gold_files, result, agent.max_turns)

    record = {
        "instance_id": instance_id,
        "elapsed_seconds": elapsed,
        "n_tool_calls": len(result.trace),
        "n_model_turns": len(result.usage),
        "tools_used": [t.tool for t in result.trace],
        "patch_applied": result.patch_applied,
        "final_diff": final_diff,
        "gold_files": sorted(gold_files),
        "final_answer": result.answer,
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_completion,
        "cost_usd": cost,
        "heuristic_failure_category": category,
        "trace": [asdict(t) for t in result.trace],
    }
    print(f"  [{instance_id}] {elapsed:.0f}s, {len(result.trace)} tool calls, "
          f"patch_applied={result.patch_applied}, cost=${cost:.4f}, category={category}")
    return record


def run_harness_scoring(instance_ids: list[str], records: dict[str, dict]) -> Path:
    preds_path = OUT_DIR / "preds_phase4.jsonl"
    with preds_path.open("w") as f:
        for iid in instance_ids:
            f.write(json.dumps({
                "instance_id": iid,
                "model_patch": records[iid]["final_diff"],
                "model_name_or_path": f"patchloop-{MODEL}",
            }) + "\n")

    cmd = [
        sys.executable, "-m", "swebench.harness.run_evaluation",
        "-d", DATASET,
        "-p", str(preds_path),
        "-i", *instance_ids,
        "--run_id", RUN_ID,
        "--max_workers", "3",
        "--report_dir", str(OUT_DIR),
    ]
    subprocess.run(cmd, check=False)
    return OUT_DIR / f"patchloop-{MODEL}.{RUN_ID}.json"


def main(instance_ids: list[str]):
    load_dotenv()
    all_rows = {r["instance_id"]: r for r in load_dataset(DATASET, split="test")}
    rows = [all_rows[iid] for iid in instance_ids]

    client = OpenAI()
    records: dict[str, dict] = {}
    partial_path = OUT_DIR / "batch_results_partial.json"
    print(f"=== Running {len(rows)} instances ===")
    for row in rows:
        try:
            records[row["instance_id"]] = run_one(client, row)
        except Exception as e:
            print(f"  [{row['instance_id']}] FAILED (infra/API error, not scored): {e}")
            records[row["instance_id"]] = {
                "instance_id": row["instance_id"],
                "error": str(e),
                "final_diff": "",
                "cost_usd": 0.0,
                "total_prompt_tokens": 0,
                "total_completion_tokens": 0,
            }
        # Write after every instance so a later failure doesn't lose
        # already-computed (and already-paid-for) results.
        partial_path.write_text(json.dumps(records, indent=2, default=str))

    print("\n=== Scoring with official swebench harness ===")
    report_path = run_harness_scoring(instance_ids, records)
    resolved_ids = []
    unresolved_ids = list(instance_ids)
    if report_path.exists():
        report = json.loads(report_path.read_text())
        resolved_ids = report.get("resolved_ids", [])
        unresolved_ids = report.get("unresolved_ids", [])

    total_cost = sum(r["cost_usd"] for r in records.values())
    total_prompt = sum(r["total_prompt_tokens"] for r in records.values())
    total_completion = sum(r["total_completion_tokens"] for r in records.values())

    print(f"\n=== Summary ===")
    print(f"resolved: {len(resolved_ids)}/{len(instance_ids)} -- {resolved_ids}")
    print(f"unresolved: {unresolved_ids}")
    print(f"total cost: ${total_cost:.4f} ({total_prompt} prompt + {total_completion} completion tokens)")

    out = {
        "run_id": RUN_ID,
        "model": MODEL,
        "instance_ids": instance_ids,
        "resolved_ids": resolved_ids,
        "unresolved_ids": unresolved_ids,
        "total_cost_usd": total_cost,
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_completion,
        "records": records,
    }
    out_path = OUT_DIR / "batch_results.json"
    out_path.write_text(json.dumps(out, indent=2, default=str))
    print(f"\nFull results written to {out_path}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: python run_batch.py <instance_id> [<instance_id> ...]")
        sys.exit(1)
    main(sys.argv[1:])
