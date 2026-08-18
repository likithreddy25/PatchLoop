# PatchLoop

A tool-using coding agent evaluated against real GitHub issues from
[SWE-bench Lite](https://www.swebench.com/) (Jimenez et al., *SWE-bench:
Can Language Models Resolve Real-World GitHub Issues?*). Given a real
issue and a snapshot of the repo it was filed against, the agent explores
the codebase with tools (read file, grep-based search, run tests),
proposes a patch, and iterates on test failures — the same loop a coding
agent like Codex actually runs.

This is a portfolio project demonstrating agent-building and evaluation
skills (tool-use loops, eval harnesses, controlled experiments on
prompting/context strategy), not an official SWE-bench submission. See
**Non-negotiables** below for scope.

## Build status

**Phase 1 — harness sanity check: done, verified 2026-08-18.**
Confirmed the evaluation harness itself is trustworthy *before* writing
any agent code: on 3 real SWE-bench Lite instances
(`pytest-dev__pytest-6116`, `django__django-15061`,
`mwaskom__seaborn-3010`), each instance's FAIL_TO_PASS tests genuinely
fail on the unmodified base commit, and applying the instance's own gold
reference patch (via the official `swebench` package's
`run_evaluation -p gold`) makes all FAIL_TO_PASS tests pass without
breaking any PASS_TO_PASS test (3/3 resolved). Full detail, raw reports,
and the one non-obvious environment fix (Apple Silicon + x86_64-only
Docker images) in [`eval/sanity_check/RESULTS.md`](eval/sanity_check/RESULTS.md).
Cost: $0 (no LLM calls).

**Phase 2 — agent tool loop: not started.**
**Phase 3 — one real task end-to-end: not started.**
**Phase 4 — eval harness at scale: not started.**
**Phase 5 — context-construction experiment: not started.**
**Phase 6 — cost tracking: not started.**
**Phase 7 — final repo structure & polish: not started.**

## Repo layout

```
agent/        tool implementations, agent loop
sandbox/      Docker orchestration for running instances safely
eval/         harness: instance selection, run orchestration, scoring
experiments/  the 3 context-strategy variants + comparison reporting
tests/        offline, mocked-client tests for the agent loop and tools
docs/         architecture notes
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in ANTHROPIC_API_KEY
```

Requires Docker. Official SWE-bench images are x86_64-only; on Apple
Silicon, pre-pull with `docker pull --platform linux/amd64 <image>` (see
`eval/sanity_check/RESULTS.md` for why).

## Non-negotiables

- No fabricated solve rates, failure categories, or cost numbers. If a
  phase isn't done or verified, this README says so explicitly.
- All LLM-generated patches execute inside Docker, never on the host.
- Batch evals (Phase 4+) require explicit confirmation of task count and
  approximate cost before running.
- This does not claim to "solve" or "beat" SWE-bench, and makes no
  comparison to the official leaderboard — it's a small subset run for
  learning and portfolio purposes.

## Cost

$0 spent so far (Phase 1 used no LLM calls). Will be tracked here with
real per-run numbers pulled from API usage fields starting in Phase 3.

## Citation

SWE-bench: Jimenez, C.E., et al. "SWE-bench: Can Language Models Resolve
Real-World GitHub Issues?" https://www.swebench.com/
