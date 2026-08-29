# Phase 8 — scaled evaluation (50 instances, seeded random sample)

**Model: `gpt-5.6-luna`. Run 2026-08-29. Solve rate: 17/50 (34.0%, Wilson
95% CI 22.4–47.8%). Total real cost: $2.2253** (10,841,715 prompt +
47,456 completion tokens, summed from the OpenAI API's own `usage` field
per turn — not estimated). Agent wall-clock: 52 min; scoring adds ~10 min.
All 50 scored with the official `swebench` harness (v5.0.1), the same one
verified against gold patches in [Phase 1](../sanity_check/RESULTS.md).

Reproduce: `python eval/phase8/run_batch.py --n 50 --seed 20260829`.

## Why this run exists

[Phase 4](../phase4/RESULTS.md) reported 3/5 (60%) on five instances
**chosen for small gold patches**. That number is not an estimate of
anything: the sample is tiny and selected for easiness. This phase fixes
both problems — 50 instances drawn uniformly at random (seed `20260829`)
from the full 300-instance SWE-bench Lite test split, no filtering on
patch size or difficulty.

**34% on a random sample, not 60% on an easy one, is the honest number**,
and even 34% carries a ±12-point confidence interval. It is still a
single-model, single-run, 50-instance result, and it is still not a
leaderboard submission.

Sample composition (follows Lite's own repo mix): django 21, sympy 13,
matplotlib 4, sphinx 4, pylint 3, pytest 2, scikit-learn 2, astropy 1.

| Repo | Resolved |
|---|---|
| django/django | 8/21 |
| sympy/sympy | 6/13 |
| matplotlib/matplotlib | 1/4 |
| pylint-dev/pylint | 1/3 |
| scikit-learn/scikit-learn | 1/2 |
| astropy/astropy | 0/1 |
| pytest-dev/pytest | 0/2 |
| sphinx-doc/sphinx | 0/4 |

## Failure taxonomy (33 unresolved)

| Category | Count | What it means |
|---|---|---|
| `incomplete_or_incorrect_fix` | 17 | Patch applied, touched at least one gold-patch file, tests still fail |
| `ran_out_of_turns` | 6 | Hit the 15-model-turn budget |
| `patch_failed_to_apply` | 5 | Agent tried `apply_patch`, ended with no net diff |
| `wrong_file_located` | 4 | Patch applied, but touched none of the gold patch's files |
| `no_patch_produced` | 1 | Explored, never attempted a patch |
| `infra_or_api_error` | 0 | No instance was lost to Docker or API failures |

**Method:** heuristic first pass in `categorize_failure()`, then spot-checked
against the raw traces (all traces are in `batch_results.json`; the
per-category checks below are the ones I actually read). Labels are a
first-pass classification, not ground truth — `incomplete_or_incorrect_fix`
in particular is a residual bucket that mixes "right idea, wrong edit" with
"right file, wrong function".

**One bug found while categorizing, inherited from Phase 4:** the
out-of-turns test was `len(result.trace) >= max_turns` — comparing *tool
calls* against a *model-turn* budget. A single turn can emit several tool
calls, so 11 instances were labelled `ran_out_of_turns` when only 6
actually exhausted the budget. Fixed here to use `n_model_turns`, and
`--relabel` recomputes categories from saved results without re-running
anything.

## The dominant failure mode: multi-hunk patches almost never apply

Across the batch, `apply_patch` was called 156 times and **failed 79 times
(51%)**. Splitting those by patch shape:

| Patch shape | Applied | Failed | Success rate |
|---|---|---|---|
| Single hunk | 75 | 2 | **97%** |
| Multiple hunks | 2 | 77 | **2.5%** |

Every one of the 156 calls used OpenAI's `*** Begin Patch` pseudo-diff
format, so all of them go through `_parse_openai_patch()` in
[`agent/tools.py`](../../agent/tools.py). That parser concatenates *all*
hunks for a file into a single before/after string and replaces it as one
contiguous block — the `@@` separators are discarded. For a two-hunk edit
that requires both hunks' context to appear back-to-back in the file,
which essentially never happens, so the edit fails with `context block not
found`.

Phase 4 saw this once (`pylint-dev__pylint-7080`) and described it as a
limitation of exact-substring matching. At 50 instances it is clearly the
single biggest mechanical defect in the agent: 34 of 50 instances hit at
least one failed apply, and 10 instances *still resolved* despite one —
meaning the agent regularly burns turns recovering from a tool bug rather
than from a reasoning error. **This is a tool bug, not a model capability
limit**, and fixing it (split hunks, match each independently, fall back to
fuzzy context matching) is the highest-value next change.

### Spot-check: `matplotlib__matplotlib-23563`

Worth reading in full in `batch_results.json` — it shows three distinct
problems in one trace:

1. Applied a patch that only added a comment.
2. Applied a second patch that removed that comment (net zero change).
3. Attempted the actual fix — two hunks, `set_data_3d` plus new
   `set_xdata`/`set_ydata` methods — which failed with `context block not
   found`.

Final `git diff` was empty, yet the agent's closing answer says
"Implemented and verified... Test passed: 1 passed". It had run an
unrelated existing test and read its pass as confirmation. Same
self-verification weakness Phase 3 and Phase 4 found, now with a clean
example: the agent's own success claim is not correlated with the harness
result, which is exactly why scoring is done by the official harness and
never by the agent.

### Other spot-checked categories

- `no_patch_produced` (`django__django-15781`): 12 tool calls, all
  `search_codebase`/`read_file`, never attempted an edit, stopped at 7
  turns — gave up rather than ran out of budget.
- `wrong_file_located` (4 instances, e.g. `django__django-11964`,
  `sympy__sympy-12419`): the agent did produce an applied patch in a
  plausible file, just not one the gold patch touches. Note this label is
  file-level only; touching a gold file is necessary, not sufficient.
- `patch_failed_to_apply` (5 instances): all five are the multi-hunk case
  above (`pytest-dev__pytest-5692`, `sphinx-doc__sphinx-8435`,
  `sympy__sympy-11870`, `sympy__sympy-14308`, and matplotlib-23563).

## Per-instance results

| Instance | Resolved | Model turns | Tool calls | Wall-clock | Cost | Category |
|---|---|---|---|---|---|---|
| `astropy__astropy-7746` | no | 11 | 13 | 52s | $0.0565 | incomplete_or_incorrect_fix |
| `django__django-10914` | yes | 7 | 10 | 24s | $0.0164 | -- |
| `django__django-11019` | no | 10 | 13 | 26s | $0.0340 | incomplete_or_incorrect_fix |
| `django__django-11179` | yes | 6 | 11 | 13s | $0.0185 | -- |
| `django__django-11564` | no | 15 | 20 | 48s | $0.0266 | ran_out_of_turns |
| `django__django-11742` | no | 8 | 11 | 31s | $0.0306 | incomplete_or_incorrect_fix |
| `django__django-11964` | no | 13 | 15 | 77s | $0.0519 | wrong_file_located |
| `django__django-11999` | yes | 14 | 15 | 111s | $0.0747 | -- |
| `django__django-12284` | no | 12 | 15 | 126s | $0.0854 | incomplete_or_incorrect_fix |
| `django__django-12308` | no | 14 | 19 | 60s | $0.0419 | incomplete_or_incorrect_fix |
| `django__django-12453` | yes | 9 | 12 | 35s | $0.0245 | -- |
| `django__django-12747` | no | 15 | 16 | 34s | $0.0443 | ran_out_of_turns |
| `django__django-12983` | no | 6 | 8 | 24s | $0.0069 | incomplete_or_incorrect_fix |
| `django__django-13028` | yes | 12 | 16 | 92s | $0.0718 | -- |
| `django__django-13448` | no | 12 | 16 | 51s | $0.0353 | incomplete_or_incorrect_fix |
| `django__django-14238` | no | 10 | 12 | 49s | $0.0316 | incomplete_or_incorrect_fix |
| `django__django-14534` | yes | 10 | 13 | 64s | $0.0554 | -- |
| `django__django-14787` | yes | 9 | 10 | 40s | $0.0167 | -- |
| `django__django-14997` | no | 9 | 12 | 44s | $0.0287 | wrong_file_located |
| `django__django-14999` | yes | 6 | 7 | 63s | $0.0435 | -- |
| `django__django-15781` | no | 7 | 12 | 33s | $0.0073 | no_patch_produced |
| `django__django-15790` | no | 11 | 11 | 22s | $0.0070 | incomplete_or_incorrect_fix |
| `matplotlib__matplotlib-23563` | no | 7 | 10 | 66s | $0.0377 | patch_failed_to_apply |
| `matplotlib__matplotlib-23987` | no | 10 | 13 | 145s | $0.1037 | incomplete_or_incorrect_fix |
| `matplotlib__matplotlib-25079` | no | 15 | 18 | 194s | $0.1316 | ran_out_of_turns |
| `matplotlib__matplotlib-26020` | yes | 14 | 18 | 76s | $0.0518 | -- |
| `pylint-dev__pylint-5859` | yes | 8 | 10 | 24s | $0.0068 | -- |
| `pylint-dev__pylint-6506` | no | 7 | 12 | 24s | $0.0077 | wrong_file_located |
| `pylint-dev__pylint-7114` | no | 15 | 21 | 38s | $0.0402 | ran_out_of_turns |
| `pytest-dev__pytest-5692` | no | 15 | 17 | 49s | $0.0388 | patch_failed_to_apply |
| `pytest-dev__pytest-8906` | no | 11 | 14 | 40s | $0.0393 | incomplete_or_incorrect_fix |
| `scikit-learn__scikit-learn-11040` | no | 11 | 15 | 45s | $0.0433 | incomplete_or_incorrect_fix |
| `scikit-learn__scikit-learn-14894` | yes | 7 | 7 | 35s | $0.0119 | -- |
| `sphinx-doc__sphinx-7686` | no | 7 | 10 | 24s | $0.0114 | incomplete_or_incorrect_fix |
| `sphinx-doc__sphinx-7738` | no | 8 | 12 | 18s | $0.0237 | incomplete_or_incorrect_fix |
| `sphinx-doc__sphinx-8435` | no | 12 | 17 | 125s | $0.0915 | patch_failed_to_apply |
| `sphinx-doc__sphinx-8506` | no | 10 | 13 | 37s | $0.0233 | incomplete_or_incorrect_fix |
| `sympy__sympy-11870` | no | 12 | 14 | 74s | $0.0571 | patch_failed_to_apply |
| `sympy__sympy-11897` | no | 15 | 21 | 220s | $0.1474 | ran_out_of_turns |
| `sympy__sympy-12419` | no | 8 | 11 | 36s | $0.0235 | wrong_file_located |
| `sympy__sympy-12481` | yes | 7 | 8 | 34s | $0.0294 | -- |
| `sympy__sympy-14308` | no | 14 | 14 | 25s | $0.0291 | patch_failed_to_apply |
| `sympy__sympy-14396` | yes | 14 | 16 | 33s | $0.0190 | -- |
| `sympy__sympy-14774` | yes | 9 | 11 | 71s | $0.0620 | -- |
| `sympy__sympy-17022` | yes | 10 | 11 | 52s | $0.0336 | -- |
| `sympy__sympy-20049` | no | 10 | 10 | 20s | $0.0122 | incomplete_or_incorrect_fix |
| `sympy__sympy-21171` | no | 7 | 10 | 124s | $0.0895 | incomplete_or_incorrect_fix |
| `sympy__sympy-21379` | no | 15 | 20 | 308s | $0.2041 | ran_out_of_turns |
| `sympy__sympy-22714` | yes | 9 | 12 | 36s | $0.0242 | -- |
| `sympy__sympy-24213` | yes | 10 | 10 | 29s | $0.0220 | -- |

## Behavior stats

- Mean 10.5 model turns per instance (budget 15); 6 instances hit the cap.
- `run_tests` was used in 43/50 instances — and in all 17 resolved ones.
- Cost: $0.0445 mean per instance, $0.1309 per resolved instance.
- Median instance wall-clock: 44s (excludes harness scoring).

## What this does and does not support

Supported: this agent, this model, this prompt, 15 turns, resolves about a
third of a random SWE-bench Lite sample, for roughly 4.5 cents an
instance; its most common mechanical failure is a patch-application bug,
and its self-verification is unreliable.

Not supported: any comparison to leaderboard systems (different scaffolds,
models, and often the full 300), any claim about a specific number beyond
its confidence interval, and any claim that 34% would hold on the other
250 instances.

## Files

- `run_batch.py` — runner (seeded sampling, chunked run/score/prune,
  resumable, `--relabel`).
- `batch_results.json` — full per-instance records including every trace.
- `results_partial.json` — incremental checkpoint written after each
  instance and each scored chunk.
- `preds_phase8_batch_c*.jsonl`, `patchloop-gpt-5.6-luna.phase8_batch_c*.json`
  — harness predictions and official reports, one pair per chunk of 10.
