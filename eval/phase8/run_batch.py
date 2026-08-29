"""Phase 8: scaled-up evaluation -- run PatchLoopAgent against a seeded
random sample of SWE-bench Lite, score with the official swebench harness,
and emit a per-instance failure taxonomy.

Differences from eval/phase4/run_batch.py (5 hand-picked instances):

  * The sample is drawn with a declared seed from the full 300-instance
    Lite test split, so it is reproducible and *not* filtered to small
    gold patches -- Phase 4's selection biased toward easy instances,
    which makes its 3/5 unusable as a solve-rate estimate.
  * Runs are resumable: every completed instance is written to
    results_partial.json and skipped on a re-run, so an interrupted batch
    never re-pays for work already done.
  * Work is chunked -- agent runs, then harness scoring, then image
    removal, one chunk at a time. Each SWE-bench eval image is ~3GB, so
    scoring 50 instances in a single pass would need ~140GB of disk;
    chunking keeps the working set bounded.
  * Failure categories distinguish patch-application failures and
    infrastructure/API errors, which Phase 4 lumped into
    "incomplete_or_incorrect_fix" / silently dropped.

Usage:
    python eval/phase8/run_batch.py --n 50 --seed 20260829
    python eval/phase8/run_batch.py --instances a__b-1 c__d-2
"""
from __future__ import annotations

import argparse
import json
import random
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
MAX_TURNS = 15
OUT_DIR = Path(__file__).parent
RUN_ID = "phase8_batch"

# Same confirmed live pricing used from Phase 3 onward
# (developers.openai.com/api/docs/models/gpt-5.6-luna).
PRICE_PER_1M_INPUT = 0.20
PRICE_PER_1M_OUTPUT = 1.20


def sample_instance_ids(all_ids: list[str], n: int, seed: int) -> list[str]:
    """Reproducible uniform sample. Sorting first makes the result depend
    only on (n, seed), not on dataset row order.
    """
    return sorted(random.Random(seed).sample(sorted(all_ids), n))


def gold_patch_files(patch_text: str) -> set[str]:
    return set(re.findall(r"^diff --git a/(\S+) b/\S+", patch_text, re.MULTILINE))


def diff_touched_files(diff_text: str) -> set[str]:
    return set(re.findall(r"^diff --git a/(\S+) b/\S+", diff_text, re.MULTILINE))


def categorize_failure(record: dict, max_turns: int = MAX_TURNS) -> str:
    """Heuristic first pass over an already-built record. Labels are
    spot-checked against traces in eval/phase8/RESULTS.md; they are not
    presented as ground truth.

    Turn exhaustion is measured with n_model_turns, not the number of tool
    calls: max_turns bounds model turns, and a single turn can emit several
    tool calls, so eval/phase4's len(trace) test labelled instances that
    stopped voluntarily as out-of-budget.
    """
    if "error" in record:
        return "infra_or_api_error"
    diff_text = record["final_diff"]
    out_of_turns = record["n_model_turns"] >= max_turns
    if not diff_text.strip():
        if "apply_patch" in record["tools_used"]:
            return "patch_failed_to_apply"
        return "ran_out_of_turns" if out_of_turns else "no_patch_produced"
    if out_of_turns:
        return "ran_out_of_turns"
    touched = diff_touched_files(diff_text)
    gold_files = set(record["gold_files"])
    if gold_files and not (touched & gold_files):
        return "wrong_file_located"
    return "incomplete_or_incorrect_fix"


def run_one(client, row: dict) -> dict:
    instance_id = row["instance_id"]
    executor = DockerExecutor(
        image=row["image"],
        name=f"patchloop-phase8-{instance_id.lower().replace('_', '-')}",
    )
    started = time.time()
    with executor:
        agent = PatchLoopAgent(
            client=client, executor=executor, model=MODEL, workdir=WORKDIR, max_turns=MAX_TURNS
        )
        result = agent.run(row["problem_statement"])
        final_diff = executor.run(["git", "diff"], cwd=WORKDIR).output
    elapsed = time.time() - started

    total_prompt = sum(u.prompt_tokens for u in result.usage)
    total_completion = sum(u.completion_tokens for u in result.usage)
    cost = (total_prompt / 1_000_000) * PRICE_PER_1M_INPUT + (total_completion / 1_000_000) * PRICE_PER_1M_OUTPUT
    gold_files = gold_patch_files(row["patch"])

    record = {
        "instance_id": instance_id,
        "repo": row["repo"],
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
        "trace": [asdict(t) for t in result.trace],
    }
    record["heuristic_failure_category"] = categorize_failure(record)
    print(
        f"  [{instance_id}] {elapsed:.0f}s, {len(result.trace)} tool calls, "
        f"patch_applied={result.patch_applied}, cost=${cost:.4f}, "
        f"category={record['heuristic_failure_category']}",
        flush=True,
    )
    return record


def error_record(instance_id: str, repo: str, exc: Exception) -> dict:
    return {
        "instance_id": instance_id,
        "repo": repo,
        "error": f"{type(exc).__name__}: {exc}",
        "final_diff": "",
        "cost_usd": 0.0,
        "total_prompt_tokens": 0,
        "total_completion_tokens": 0,
        "heuristic_failure_category": "infra_or_api_error",
    }


def remove_images(rows: list[dict]) -> None:
    """Reclaim disk between chunks: ~3GB per SWE-bench eval image."""
    for row in rows:
        subprocess.run(
            ["docker", "rmi", "-f", row["image"]],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )


def run_harness_scoring(
    instance_ids: list[str], records: dict[str, dict], max_workers: int, run_id: str
) -> Path:
    preds_path = OUT_DIR / f"preds_{run_id}.jsonl"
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
        "--run_id", run_id,
        "--max_workers", str(max_workers),
        "--report_dir", str(OUT_DIR),
    ]
    subprocess.run(cmd, check=False)
    return OUT_DIR / f"patchloop-{MODEL}.{run_id}.json"


def load_partial(path: Path) -> dict[str, dict]:
    if path.exists():
        return json.loads(path.read_text())
    return {}


def write_summary(instance_ids: list[str], records: dict[str, dict], args) -> None:
    resolved_ids = [i for i in instance_ids if records[i].get("resolved")]
    unresolved_ids = [i for i in instance_ids if not records[i].get("resolved")]

    taxonomy: dict[str, int] = {}
    for iid in unresolved_ids:
        cat = records[iid].get("heuristic_failure_category") or "unknown"
        taxonomy[cat] = taxonomy.get(cat, 0) + 1

    total_cost = sum(r["cost_usd"] for r in records.values())
    total_prompt = sum(r["total_prompt_tokens"] for r in records.values())
    total_completion = sum(r["total_completion_tokens"] for r in records.values())

    print("\n=== Summary ===")
    print(f"resolved: {len(resolved_ids)}/{len(instance_ids)}")
    print(f"failure taxonomy: {json.dumps(taxonomy, indent=2)}")
    print(f"total cost: ${total_cost:.4f} ({total_prompt} prompt + {total_completion} completion tokens)")

    out = {
        "run_id": RUN_ID,
        "model": MODEL,
        "dataset": DATASET,
        "sample": {"n": len(instance_ids), "seed": args.seed, "explicit": bool(args.instances)},
        "instance_ids": instance_ids,
        "resolved_ids": resolved_ids,
        "unresolved_ids": unresolved_ids,
        "failure_taxonomy": taxonomy,
        "total_cost_usd": total_cost,
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_completion,
        "records": records,
    }
    out_path = OUT_DIR / "batch_results.json"
    out_path.write_text(json.dumps(out, indent=2, default=str))
    print(f"\nFull results written to {out_path}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=50, help="sample size from SWE-bench Lite test split")
    ap.add_argument("--seed", type=int, default=20260829, help="sampling seed (declared in RESULTS.md)")
    ap.add_argument("--instances", nargs="*", default=None, help="explicit instance ids (overrides --n/--seed)")
    ap.add_argument("--chunk-size", type=int, default=10, help="instances per run+score+prune cycle")
    ap.add_argument("--relabel", action="store_true",
                    help="recompute failure categories from saved results; no API or Docker calls")
    ap.add_argument("--max-workers", type=int, default=2, help="swebench harness workers")
    args = ap.parse_args()

    load_dotenv()
    all_rows = {r["instance_id"]: r for r in load_dataset(DATASET, split="test")}
    instance_ids = args.instances or sample_instance_ids(list(all_rows), args.n, args.seed)

    partial_path = OUT_DIR / "results_partial.json"
    records = load_partial(partial_path)

    if args.relabel:
        for iid in instance_ids:
            rec = records[iid]
            rec["heuristic_failure_category"] = None if rec.get("resolved") else categorize_failure(rec)
        partial_path.write_text(json.dumps(records, indent=2, default=str))
        write_summary(instance_ids, records, args)
        return

    client = OpenAI()
    todo = [i for i in instance_ids if "resolved" not in records.get(i, {})]
    done = len(instance_ids) - len(todo)
    print(f"=== {len(instance_ids)} instances, {done} already scored, {len(todo)} to go ===", flush=True)

    for start in range(0, len(todo), args.chunk_size):
        chunk = todo[start:start + args.chunk_size]
        for n, iid in enumerate(chunk, start + 1):
            if iid in records:
                continue  # agent already ran; only scoring is left
            row = all_rows[iid]
            print(f"[{n}/{len(todo)}] {iid}", flush=True)
            try:
                records[iid] = run_one(client, row)
            except Exception as e:  # noqa: BLE001 -- one bad instance must not kill the batch
                print(f"  [{iid}] FAILED (infra/API error, not a model failure): {e}", flush=True)
                records[iid] = error_record(iid, row["repo"], e)
            partial_path.write_text(json.dumps(records, indent=2, default=str))

        chunk_run_id = f"{RUN_ID}_c{start // args.chunk_size}"
        print(f"\n=== Scoring {chunk_run_id} with official swebench harness ===", flush=True)
        report_path = run_harness_scoring(chunk, records, args.max_workers, chunk_run_id)
        chunk_resolved: list[str] = []
        if report_path.exists():
            chunk_resolved = json.loads(report_path.read_text()).get("resolved_ids", [])
        for iid in chunk:
            records[iid]["resolved"] = iid in chunk_resolved
            if iid in chunk_resolved:
                records[iid]["heuristic_failure_category"] = None
        partial_path.write_text(json.dumps(records, indent=2, default=str))
        remove_images([all_rows[i] for i in chunk])

    write_summary(instance_ids, records, args)


if __name__ == "__main__":
    main()
