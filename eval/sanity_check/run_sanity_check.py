"""
Phase 1 harness sanity check.

Confirms the SWE-bench evaluation harness is trustworthy before any agent
code is written. For each instance:

  1. Baseline: run the instance's own `eval_script` (which applies only
     the test_patch, not the code fix) directly in a fresh container from
     the official image, via `docker run`. Expect FAIL_TO_PASS tests to
     FAIL and PASS_TO_PASS tests to still pass.

     Note: swebench.harness.run_evaluation's own empty-patch mode
     (model_patch="") does NOT run the container at all -- it short-
     circuits instances with an empty patch straight to "unresolved"
     ("Instances with empty patches") without executing eval_script. So
     the baseline check has to be done directly against the image, not
     through the harness's predictions pipeline.

  2. Gold: run the *official* swebench.harness.run_evaluation module
     (not a hand-rolled Docker wrapper) with `-p gold`, its built-in mode
     that applies each instance's real reference patch. Expect
     resolved=True (FAIL_TO_PASS + PASS_TO_PASS all pass).

Requires: images pre-pulled for the host platform, e.g. on Apple Silicon
    docker pull --platform linux/amd64 <image>
so the harness's own `client.images.get()` finds the image in the local
cache before its `images.pull()` call (which fails on arm64 -- see
RESULTS.md).

Usage:
    python run_sanity_check.py <instance_id> [<instance_id> ...]
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPORT_DIR = Path(__file__).parent
DATASET = "SWE-bench/SWE-bench_Lite"


def run_baseline(instance_id: str) -> str:
    """Run eval_script (test_patch only, no code fix) in a fresh container."""
    from datasets import load_dataset

    ds = {r["instance_id"]: r for r in load_dataset(DATASET, split="test")}
    row = ds[instance_id]
    image = row["image"]
    eval_script = row["eval_script"]

    result = subprocess.run(
        [
            "docker", "run", "--rm", "-i", "--platform", "linux/amd64",
            "--entrypoint", "/bin/bash", image, "-s",
        ],
        input=eval_script,
        capture_output=True,
        text=True,
        timeout=600,
    )
    output = result.stdout + result.stderr
    out_path = REPORT_DIR / f"{instance_id}_baseline_output.txt"
    out_path.write_text(output)
    return output


def run_gold(instance_ids: list[str], run_id: str) -> Path:
    cmd = [
        sys.executable, "-m", "swebench.harness.run_evaluation",
        "-d", DATASET,
        "-p", "gold",
        "-i", *instance_ids,
        "--run_id", run_id,
        "--max_workers", "1",
        "--report_dir", str(REPORT_DIR),
    ]
    subprocess.run(cmd, check=False)
    return REPORT_DIR / f"gold.{run_id}.json"


if __name__ == "__main__":
    instance_ids = sys.argv[1:]
    if not instance_ids:
        print("usage: run_sanity_check.py <instance_id> [...]")
        sys.exit(1)

    for iid in instance_ids:
        print(f"=== Baseline (no code patch) for {iid} ===")
        output = run_baseline(iid)
        start = output.find(">>>>> Start Test Output")
        end = output.find(">>>>> End Test Output")
        print(output[max(0, start - 50):end + 30] if start != -1 else output[-2000:])

    print(f"\n=== Gold patch check for {instance_ids} ===")
    gold_report = run_gold(instance_ids, "sanity_gold_rerun")
    print(f"Gold-patch report: {gold_report}")
