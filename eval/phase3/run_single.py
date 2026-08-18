"""Phase 3: run PatchLoopAgent against exactly one real SWE-bench Lite
instance with a live LLM call, log the full trace, and score the result
with the same official swebench harness verified in Phase 1.

Usage:
    python eval/phase3/run_single.py <instance_id>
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

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from agent.loop import PatchLoopAgent  # noqa: E402
from sandbox.docker_executor import DockerExecutor  # noqa: E402

DATASET = "SWE-bench/SWE-bench_Lite"
MODEL = "gpt-5.6-luna"
WORKDIR = "/testbed"
OUT_DIR = Path(__file__).parent

# Confirmed 2026-08-18 via OpenAI's own developer docs
# (developers.openai.com/api/docs/models/gpt-5.6-luna) and cross-checked
# against OpenRouter's listing -- not estimated.
PRICE_PER_1M_INPUT = 0.20
PRICE_PER_1M_OUTPUT = 1.20


def get_final_diff(executor: DockerExecutor) -> str:
    result = executor.run(["git", "diff"], cwd=WORKDIR)
    return result.output


def run_harness_scoring(instance_id: str, model_patch: str, run_id: str) -> Path:
    preds_path = OUT_DIR / f"preds_{run_id}.jsonl"
    with preds_path.open("w") as f:
        f.write(json.dumps({
            "instance_id": instance_id,
            "model_patch": model_patch,
            "model_name_or_path": f"patchloop-{MODEL}",
        }) + "\n")

    cmd = [
        sys.executable, "-m", "swebench.harness.run_evaluation",
        "-d", DATASET,
        "-p", str(preds_path),
        "-i", instance_id,
        "--run_id", run_id,
        "--max_workers", "1",
        "--report_dir", str(OUT_DIR),
    ]
    subprocess.run(cmd, check=False)
    return OUT_DIR / f"patchloop-{MODEL}.{run_id}.json"


def main(instance_id: str):
    load_dotenv()
    row = {r["instance_id"]: r for r in load_dataset(DATASET, split="test")}[instance_id]

    print(f"=== {instance_id} ===")
    print(f"repo: {row['repo']}")
    print(f"image: {row['image']}")
    print(f"FAIL_TO_PASS: {row['FAIL_TO_PASS']}")
    print(f"PASS_TO_PASS ({len(row['PASS_TO_PASS'])} tests)")
    print()
    print("problem_statement:")
    print(row["problem_statement"])
    print()

    client = OpenAI()
    executor = DockerExecutor(image=row["image"], name=f"patchloop-phase3-{instance_id.lower().replace('_', '-')}")

    started = time.time()
    with executor:
        agent = PatchLoopAgent(client=client, executor=executor, model=MODEL, workdir=WORKDIR, max_turns=15)
        result = agent.run(row["problem_statement"])
        final_diff = get_final_diff(executor)
    elapsed = time.time() - started

    total_prompt = sum(u.prompt_tokens for u in result.usage)
    total_completion = sum(u.completion_tokens for u in result.usage)
    cost = (total_prompt / 1_000_000) * PRICE_PER_1M_INPUT + (total_completion / 1_000_000) * PRICE_PER_1M_OUTPUT

    print(f"=== Agent finished in {elapsed:.0f}s, {len(result.trace)} tool calls, "
          f"{len(result.usage)} model turns ===")
    print(f"patch_applied (agent's own apply_patch tool reported success): {result.patch_applied}")
    print(f"final answer: {result.answer}")
    print(f"tokens: {total_prompt} prompt + {total_completion} completion")
    print(f"cost: ${cost:.4f}")
    print()
    print("=== final git diff ===")
    print(final_diff if final_diff.strip() else "(empty -- no changes were made)")

    run_id = f"phase3_{instance_id.lower().replace('__', '_').replace('-', '_')}"
    trace_path = OUT_DIR / f"trace_{run_id}.json"
    trace_path.write_text(json.dumps({
        "instance_id": instance_id,
        "model": MODEL,
        "elapsed_seconds": elapsed,
        "trace": [asdict(t) for t in result.trace],
        "messages": result.messages,
        "usage": [asdict(u) for u in result.usage],
        "total_prompt_tokens": total_prompt,
        "total_completion_tokens": total_completion,
        "cost_usd": cost,
        "final_answer": result.answer,
        "final_diff": final_diff,
    }, indent=2, default=str))
    print(f"\nFull trace written to {trace_path}")

    if not final_diff.strip():
        print("\nNo diff produced -- skipping harness scoring (nothing to score).")
        return

    print("\n=== Scoring with official swebench harness ===")
    report_path = run_harness_scoring(instance_id, final_diff, run_id)
    if report_path.exists():
        report = json.loads(report_path.read_text())
        resolved = instance_id in report.get("resolved_ids", [])
        print(f"resolved: {resolved}")
        print(f"resolved_ids: {report.get('resolved_ids')}")
        print(f"unresolved_ids: {report.get('unresolved_ids')}")
    else:
        print(f"No report found at {report_path} -- check harness output above for errors.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("usage: python run_single.py <instance_id>")
        sys.exit(1)
    main(sys.argv[1])
