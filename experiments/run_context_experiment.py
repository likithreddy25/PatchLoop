"""Phase 5: context-construction experiment.

Re-runs the same 5 instances from eval/phase4/ under two new context
strategies and compares against the third (already have real data for
it -- no need to re-spend):

  (a) naive    -- dump full contents of likely-relevant files up front,
                  no search/read tools (agent/context_builder.py)
  (b) targeted -- dump only grep-matched snippets of those same files,
                  no search/read tools (agent/context_builder.py)
  (c) iterative -- the existing PatchLoopAgent, explores step by step via
                  search_codebase/read_file. This is exactly what Phase 4
                  already ran, so (c)'s results are read from
                  eval/phase4/batch_results.json and
                  eval/phase4/patchloop-gpt-5.6-luna.phase4_batch.json
                  rather than re-run.

For (a)/(b), the agent only gets apply_patch and run_tests -- the point
is to isolate "how much pre-built context, in what form" as the one
variable, not to also let it fall back on exploration.

Usage:
    python experiments/run_context_experiment.py
"""
from __future__ import annotations

import json
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

from datasets import load_dataset
from dotenv import load_dotenv
from openai import OpenAI

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.context_builder import build_naive_context, build_targeted_context  # noqa: E402
from agent.loop import SYSTEM_PROMPT_NO_EXPLORATION, PatchLoopAgent  # noqa: E402
from sandbox.docker_executor import DockerExecutor  # noqa: E402

DATASET = "SWE-bench/SWE-bench_Lite"
MODEL = "gpt-5.6-luna"
WORKDIR = "/testbed"
OUT_DIR = Path(__file__).parent
PHASE4_DIR = Path(__file__).resolve().parents[1] / "eval" / "phase4"

INSTANCE_IDS = [
    "pytest-dev__pytest-6116",
    "mwaskom__seaborn-3010",
    "sympy__sympy-18057",
    "django__django-14915",
    "pylint-dev__pylint-7080",
]

# Confirmed 2026-08-18 via OpenAI's own developer docs, cross-checked
# against OpenRouter -- not estimated.
PRICE_PER_1M_INPUT = 0.20
PRICE_PER_1M_OUTPUT = 1.20

NO_EXPLORATION_TOOLS = {"apply_patch", "run_tests"}
STRATEGY_MAX_TURNS = 8  # fewer than iterative's 15 -- no exploration needed


def run_one(client, row: dict, strategy: str) -> dict:
    instance_id = row["instance_id"]
    executor = DockerExecutor(
        image=row["image"],
        name=f"patchloop-phase5-{strategy}-{instance_id.lower().replace('_', '-')}",
    )
    started = time.time()
    with executor:
        if strategy == "naive":
            extra_context = build_naive_context(executor, row["problem_statement"], workdir=WORKDIR)
        elif strategy == "targeted":
            extra_context = build_targeted_context(executor, row["problem_statement"], workdir=WORKDIR)
        else:
            raise ValueError(strategy)

        agent = PatchLoopAgent(
            client=client,
            executor=executor,
            model=MODEL,
            workdir=WORKDIR,
            max_turns=STRATEGY_MAX_TURNS,
            enabled_tools=NO_EXPLORATION_TOOLS,
            system_prompt=SYSTEM_PROMPT_NO_EXPLORATION,
        )
        result = agent.run(row["problem_statement"], extra_context=extra_context)
        final_diff = executor.run(["git", "diff"], cwd=WORKDIR).output
    elapsed = time.time() - started

    total_prompt = sum(u.prompt_tokens for u in result.usage)
    total_completion = sum(u.completion_tokens for u in result.usage)
    cost = (total_prompt / 1_000_000) * PRICE_PER_1M_INPUT + (total_completion / 1_000_000) * PRICE_PER_1M_OUTPUT

    record = {
        "instance_id": instance_id,
        "strategy": strategy,
        "elapsed_seconds": elapsed,
        "n_tool_calls": len(result.trace),
        "n_model_turns": len(result.usage),
        "context_chars": len(extra_context),
        "patch_applied": result.patch_applied,
        "final_diff": final_diff,
        "final_answer": result.answer,
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_completion,
        "cost_usd": cost,
        "trace": [asdict(t) for t in result.trace],
    }
    print(f"  [{strategy}/{instance_id}] {elapsed:.0f}s, context={len(extra_context)} chars, "
          f"{len(result.trace)} tool calls, patch_applied={result.patch_applied}, cost=${cost:.4f}")
    return record


def run_harness_scoring(instance_ids: list[str], records: dict[str, dict], run_id: str, model_tag: str) -> Path:
    preds_path = OUT_DIR / f"preds_{run_id}.jsonl"
    with preds_path.open("w") as f:
        for iid in instance_ids:
            f.write(json.dumps({
                "instance_id": iid,
                "model_patch": records[iid]["final_diff"],
                "model_name_or_path": model_tag,
            }) + "\n")

    cmd = [
        sys.executable, "-m", "swebench.harness.run_evaluation",
        "-d", DATASET,
        "-p", str(preds_path),
        "-i", *instance_ids,
        "--run_id", run_id,
        "--max_workers", "3",
        "--report_dir", str(OUT_DIR),
    ]
    subprocess.run(cmd, check=False)
    return OUT_DIR / f"{model_tag}.{run_id}.json"


def load_iterative_results() -> dict:
    """Re-uses Phase 4's already-scored, already-paid-for iterative-strategy
    run instead of spending again on the exact same agent/instances/model.
    """
    batch = json.loads((PHASE4_DIR / "batch_results.json").read_text())
    harness_report = json.loads((PHASE4_DIR / "patchloop-gpt-5.6-luna.phase4_batch.json").read_text())
    resolved_ids = set(harness_report.get("resolved_ids", []))
    out = {}
    for iid, rec in batch["records"].items():
        out[iid] = {
            "instance_id": iid,
            "strategy": "iterative",
            "resolved": iid in resolved_ids,
            "n_tool_calls": rec.get("n_tool_calls"),
            "cost_usd": rec.get("cost_usd"),
            "patch_applied": rec.get("patch_applied"),
        }
    return out


def main(strategies: tuple[str, ...] = ("naive", "targeted")):
    load_dotenv()
    all_rows = {r["instance_id"]: r for r in load_dataset(DATASET, split="test")}
    rows = [all_rows[iid] for iid in INSTANCE_IDS]

    client = OpenAI()
    existing_path = OUT_DIR / "experiment_results.json"
    results_by_strategy: dict[str, dict[str, dict]] = (
        json.loads(existing_path.read_text()) if existing_path.exists() else {}
    )

    for strategy in strategies:
        print(f"\n=== Strategy: {strategy} ===")
        # Reuse any already-successful (non-error) records for this
        # strategy from a prior run, so re-running after a bug fix only
        # re-spends on the instance(s) that actually failed.
        records: dict[str, dict] = {
            iid: rec for iid, rec in results_by_strategy.get(strategy, {}).items()
            if "error" not in rec
        }
        partial_path = OUT_DIR / f"results_{strategy}_partial.json"
        for row in rows:
            if row["instance_id"] in records:
                print(f"  [{strategy}/{row['instance_id']}] reusing prior successful result")
                continue
            try:
                records[row["instance_id"]] = run_one(client, row, strategy)
            except Exception as e:
                print(f"  [{strategy}/{row['instance_id']}] FAILED (infra/API error, not scored): {e}")
                records[row["instance_id"]] = {
                    "instance_id": row["instance_id"], "strategy": strategy,
                    "error": str(e), "final_diff": "", "cost_usd": 0.0,
                    "total_prompt_tokens": 0, "total_completion_tokens": 0,
                }
            partial_path.write_text(json.dumps(records, indent=2, default=str))

        print(f"\n=== Scoring {strategy} with official swebench harness ===")
        report_path = run_harness_scoring(INSTANCE_IDS, records, f"phase5_{strategy}", f"patchloop-{strategy}")
        resolved_ids = []
        if report_path.exists():
            report = json.loads(report_path.read_text())
            resolved_ids = report.get("resolved_ids", [])
        for iid in INSTANCE_IDS:
            records[iid]["resolved"] = iid in resolved_ids
        results_by_strategy[strategy] = records
        partial_path.unlink(missing_ok=True)

    results_by_strategy["iterative"] = load_iterative_results()

    print("\n=== Comparison ===")
    header = f"{'instance':35s} {'naive':10s} {'targeted':10s} {'iterative':10s}"
    print(header)
    for iid in INSTANCE_IDS:
        row_str = f"{iid:35s} "
        for strat in ("naive", "targeted", "iterative"):
            resolved = results_by_strategy[strat][iid].get("resolved", False)
            row_str += f"{'RESOLVED' if resolved else 'no':10s} "
        print(row_str)

    for strat in ("naive", "targeted", "iterative"):
        n_resolved = sum(1 for r in results_by_strategy[strat].values() if r.get("resolved"))
        total_cost = sum(r.get("cost_usd", 0) or 0 for r in results_by_strategy[strat].values())
        print(f"{strat}: {n_resolved}/{len(INSTANCE_IDS)} resolved, ${total_cost:.4f} total")

    out_path = OUT_DIR / "experiment_results.json"
    out_path.write_text(json.dumps(results_by_strategy, indent=2, default=str))
    print(f"\nFull results written to {out_path}")


if __name__ == "__main__":
    # e.g. `python run_context_experiment.py targeted` to re-run just one
    # strategy without re-spending on the others.
    requested = tuple(a for a in sys.argv[1:] if a in ("naive", "targeted")) or ("naive", "targeted")
    main(requested)
