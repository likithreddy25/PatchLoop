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

**Phase 2 — agent tool loop: done, verified 2026-08-18 — offline, $0.**
Built the tool-calling agent: `read_file`, `search_codebase` (grep-based),
`run_tests`, `apply_patch` ([`agent/tools.py`](agent/tools.py)), a manual
multi-turn loop over an OpenAI-compatible chat.completions tool-calling API
([`agent/loop.py`](agent/loop.py)), and an `Executor` abstraction
([`agent/executor.py`](agent/executor.py)) so the same tool code runs
against either a plain local directory (`LocalExecutor`, used in tests) or
a live Docker container (`DockerExecutor`,
[`sandbox/docker_executor.py`](sandbox/docker_executor.py)).
**Tested (10/10 passing, `pytest tests/`)**: `tests/test_tools.py` runs
each tool against a real local git fixture repo with an actual bug
(`tests/fixtures/sample_repo/`) — confirms `run_tests` genuinely fails
before the fix and `apply_patch` + `run_tests` genuinely passes after.
`tests/test_agent_loop.py` mocks only the LLM client (a scripted 5-turn
trace: search → read → patch → test → summarize) and asserts the real
tool dispatch, patch application, and message threading (`tool_call_id` ↔
tool result pairing) all work correctly — mirrors the
mocked-client-plus-real-tools pattern from my FinSight project's
`test_agent.py`. Zero API calls, zero Docker calls, zero cost.

**Phase 3 — one real task end-to-end: done, run 2026-08-18. Cost: $0.0700
across 2 live rounds.** Model: `gpt-5.6-luna` (OpenAI's cost-optimized
tier — switched from the originally-planned Anthropic model per
direction). `DockerExecutor` verified working against a real container
first (all four tools, including the stdin-piped `apply_patch` path). Ran
the full agent against `django__django-15061` end to end — real Docker
container, real LLM calls, full trace logged. **It did not resolve the
issue, in either round.**

Round 1 ($0.0266): the agent's diagnosis was exactly right (found
`MultiWidget` in `django/forms/widgets.py`, correctly identified that
`id_for_label` was the problem), but every `apply_patch` call failed —
the model kept emitting patches in OpenAI's own `apply_patch` pseudo-diff
format (`*** Begin Patch` / `*** Update File`) instead of the real
unified diff the tool's `git apply` backend required, and never
self-corrected across 5 attempts. Fixed offline ($0 cost, 5 new tests,
15/15 passing): `apply_patch` now accepts both formats.

Round 2 ($0.0434), same instance, after the fix: the patch applied
cleanly this time, at exactly the right location — but it's the **wrong
fix**. The agent deleted `id_for_label()` entirely (literally following
the issue reporter's own suggested wording), when the gold patch instead
changes its body to `return ''`. Deleting it makes the widget inherit the
base class's behavior (still emits a `for="id_..."` attribute, just
without a suffix); the test requires no `for` attribute at all. All 3/3
FAIL_TO_PASS tests still fail — confirmed via the same official swebench
harness verified in Phase 1, not a self-check. The agent's own
verification step tested the wrong test module and misread an unrelated
import error as an environment problem, so it never actually re-ran the
tests it was trying to fix. Full trace, both rounds' exact tool-call
arguments, and the precise diff-vs-gold-patch comparison in
[`eval/phase3/RESULTS.md`](eval/phase3/RESULTS.md). Reporting both rounds
honestly rather than picking an easier instance or stopping at the first
"looks better" result — a real failure here is a fine and expected
outcome per the project's own rules.

**Phase 4 — eval harness at scale: done, run 2026-08-18. Solve rate: 3/5
(60%). Cost: $0.1807.**
5 instances across 5 different repos (`pytest-dev__pytest-6116`,
`mwaskom__seaborn-3010`, `sympy__sympy-18057`, `django__django-14915`,
`pylint-dev__pylint-7080`), chosen for small gold patches so runs stay
fast/cheap, scored with the same official swebench harness verified in
Phase 1. **Resolved:** `django__django-14915`, `mwaskom__seaborn-3010`,
`sympy__sympy-18057`. **Unresolved:** `pytest-dev__pytest-6116` (agent
added a new `-c` shortcut that collides with pytest's existing `-c`
option, instead of the gold patch's `--co`; its own test-verification
call was also broken and never caught the mistake) and
`pylint-dev__pylint-7080` (patch never applied — the multi-hunk fix here
needed context that didn't exactly match the file, exposing a real
limitation in `apply_patch`'s exact-substring matching for non-contiguous
edits, not a wrong-location error). Failure categorization is **heuristic
first, then manually verified against each failing instance's actual
trace** — stated plainly, not implied as fully automated. A transient
OpenAI rate limit crashed the first batch attempt after 2 instances;
fixed with retry-with-backoff in `agent/loop.py` and incremental result
saving in the batch runner, then re-run clean. Full per-instance
breakdown, both failures' root causes, and what they suggest for Phase 5
in [`eval/phase4/RESULTS.md`](eval/phase4/RESULTS.md). **3/5 on 5
instances is a small-sample signal, not a capability claim** — see the
non-negotiables below.

**Phase 5 — context-construction experiment: done, run 2026-08-18. Cost:
$0.0521.** Re-ran the same 5 Phase 4 instances under two new context
strategies — **naive** (dump full contents of likely-relevant files,
found via keyword-grep on the problem statement; no search/read tools)
and **targeted** (same file-finding, but only grep-matched snippets ± 5
lines, not full files) — and compared against **iterative** (Phase 4's
unmodified agent, reused rather than re-run since it's the exact same
setup). **Solve rate: naive 2/5 (40%), targeted 1/5 (20%), iterative 3/5
(60%).** Two real bugs surfaced and were fixed offline before this
comparison was valid: `build_targeted_context` had no size cap (one
instance's context reached 217K chars — bigger than naive's, which should
be structurally impossible for a "snippets only" strategy — and another
hit a live OpenAI 429 at 257K requested tokens), and `run_tests` had no
output cap at all (a third instance hit a *separate* live 429 at 385K
tokens because, without file-discovery tools, the model ran an unscoped
test command against a full test suite). Both fixed with tests
([`tests/test_context_builder.py`](tests/test_context_builder.py),
[`tests/test_tools.py`](tests/test_tools.py)), 27/27 offline passing.
The clean result: `pytest-dev__pytest-6116` fails under all three
strategies but for different reasons (naive/targeted gave up immediately
because the issue text has no real code identifiers to grep for and
keyword extraction pulled generic English words instead; iterative found
the right file via 5 exploratory searches but chose the wrong specific
fix). `django__django-14915` is the one instance only iterative solved —
the closest thing in this sample to direct evidence that reading more
code before committing to a fix beats a fixed context dump. Full
per-instance breakdown, both bugs' root causes, and the cost-per-solve
comparison (naive is actually cheapest per success, not targeted, despite
targeted being designed to be leaner) in
[`experiments/RESULTS.md`](experiments/RESULTS.md). **5 instances × 3
strategies is a small-sample signal, not a capability claim.**

**Phase 6 — cost tracking: skipped, by choice.** Cost is tracked, just
not through shared infrastructure — every phase's script pulls tokens
from the API's own `usage` field and multiplies by confirmed live
pricing (see Cost below), independently, per script. Consolidating that
into a shared module was Phase 6's job; skipped to go straight to the
final README instead. Not claiming otherwise.

**Phase 7 — repo structure & README: done.** This README, plus
[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) (system design: the
`Executor` abstraction, why the agent loop is manual, and — importantly —
which reliability fixes came from real observed failures rather than
speculative hardening, with pointers to the exact phase that found each
one).

**Phase 8 — scaled evaluation: done, run 2026-08-29. Solve rate: 17/50
(34.0%, Wilson 95% CI 22.4–47.8%). Cost: $2.2253.**
50 instances drawn uniformly at random (seed `20260829`) from the full
300-instance SWE-bench Lite test split — **no filtering on patch size or
difficulty**, unlike Phase 4's five hand-picked small-patch instances,
whose 60% is not an estimate of anything. Scored with the same official
swebench harness verified in Phase 1; no instance was lost to Docker or
API failure. Failure taxonomy across the 33 unresolved: 17
incomplete/incorrect fix, 6 out of turns, 5 patch failed to apply, 4
wrong file, 1 no patch attempted. **The headline finding is a tool bug,
not a model limit**: `apply_patch` was called 156 times and failed 79
times, and the split is stark — single-hunk patches apply 97% of the
time, multi-hunk patches 2.5%, because `_parse_openai_patch` concatenates
all of a file's hunks into one contiguous block to match. Phase 4 saw
this once and called it a limitation; at 50 instances it's the biggest
mechanical defect in the agent, and fixing it is the clearest next
experiment. Categorizing also surfaced a bug inherited from Phase 4's
runner — the out-of-turns check compared *tool calls* against a
*model-turn* budget, over-reporting that category 11 vs 6. Full
per-instance table, spot-checked traces (including one instance that
net-changed nothing yet reported "Test passed"), and reproduction command
in [`eval/phase8/RESULTS.md`](eval/phase8/RESULTS.md). **34% is a
50-instance, single-run, single-model number with a ±12-point interval —
not a leaderboard claim.**

## Context-strategy comparison (Phase 5)

Same 5 instances, same model (`gpt-5.6-luna`), same agent implementation
— only how the codebase content reaches the model differs. Full method,
per-instance breakdown, and the two real bugs found while producing this
table are in [`experiments/RESULTS.md`](experiments/RESULTS.md).

| Strategy | What it does | Solve rate | Cost | Cost/solved instance |
|---|---|---|---|---|
| **naive** | Dump full contents of likely-relevant files (found via keyword-grep on the issue text), no search/read tools | 2/5 (40%) | $0.0237 | $0.0119 |
| **targeted** | Same file-finding, but only grep-matched snippets ± 5 lines, not full files | 1/5 (20%) | $0.0284 | $0.0284 |
| **iterative** | No pre-seeded context; explores via `search_codebase`/`read_file` before deciding what to read | **3/5 (60%)** | $0.1807 | $0.0602 |

Two things worth calling out, not just the win column: **naive beat
targeted**, the opposite of what "targeted" was designed for — its
snippet format's per-block overhead partially offset the smaller content,
and its lower solve rate made its cost-per-success the worst of the
three. And **iterative's only unique win** (`django__django-14915`,
solved by no other strategy) is the closest thing in this small sample to
direct evidence that reading more code before committing to a fix beats
a fixed context dump — one instance, not a trend, but it's the shape the
experiment was built to look for.

**5 instances × 3 strategies is a small-sample signal, not a capability
claim** — see Non-negotiables below.

## Repo layout

```
agent/        tool implementations, agent loop, context builders
sandbox/      Docker orchestration for running instances safely
eval/         harness: instance selection, run orchestration, scoring
experiments/  the 3 context-strategy variants + comparison reporting
tests/        offline, mocked-client tests for the agent loop and tools
docs/         ARCHITECTURE.md -- system design and why it's built this way
```

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # fill in OPENAI_API_KEY
```

Requires Docker. Official SWE-bench images are x86_64-only; on Apple
Silicon, pre-pull with `docker pull --platform linux/amd64 <image>` (see
`eval/sanity_check/RESULTS.md` for why).

Offline tests: `pytest tests/`. They exercise the real tools against a
local git fixture through `LocalExecutor`, which shells out to whichever
`python` is on `PATH` — run them with the venv activated, or the
`run_tests` fixtures fail with `No module named pytest`.

Reproducing the Phase 8 batch (50 instances, ~$2.2 of live API calls,
~1h, ~35GB of disk churn for eval images):

```bash
python eval/phase8/run_batch.py --n 50 --seed 20260829
```

It is resumable — re-running skips instances already run and scored — and
`--relabel` recomputes the failure taxonomy from saved results with no
API or Docker calls.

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

**Total so far: $2.5281** — Phase 1 and 2 used no LLM calls; Phase 3's
two live rounds cost $0.0700; Phase 4's 5-instance batch cost $0.1807;
Phase 5's two new context-strategy runs (5 instances each) cost
$0.0237 + $0.0284 = $0.0521; Phase 8's 50-instance batch cost $2.2253.
All on `gpt-5.6-luna` at $0.20/1M input,
$1.20/1M output, confirmed live from OpenAI's own docs, not estimated,
pulled directly from the API response's `usage` field each turn
([`agent/loop.py`](agent/loop.py)). Raw per-turn numbers:
[`eval/phase3/trace_phase3_django_django_15061.json`](eval/phase3/trace_phase3_django_django_15061.json)
(round 2 only — round 1's trace file was overwritten by the re-run; its
key numbers are preserved in
[`eval/phase3/RESULTS.md`](eval/phase3/RESULTS.md)),
[`eval/phase4/batch_results.json`](eval/phase4/batch_results.json),
[`eval/phase8/batch_results.json`](eval/phase8/batch_results.json), and
[`experiments/experiment_results.json`](experiments/experiment_results.json).
Real cost tracking infrastructure across many runs is Phase 6's job — so
far this has been computed ad hoc per script, not from a shared module.

## Resume bullet

Written only from what's actually verified above — same standard as my
PortPulse project's README. Scope is deliberately named inline (50
instances, not the full benchmark) rather than left implicit.

- Built and evaluated an autonomous coding agent (codebase search, file
  read, test execution, patch application in a multi-turn tool-use loop)
  against real GitHub issues from SWE-bench Lite, using Docker-sandboxed
  execution and the official SWE-bench evaluation harness for scoring —
  first verifying the harness itself against 3 real instances before
  writing any agent code.
- Ran a 50-instance evaluation on a seeded random sample of SWE-bench
  Lite (8 open-source repos incl. Django, SymPy, matplotlib, Sphinx),
  resolving 34% at $0.13 per resolved instance, and reported it with a
  confidence interval and a per-category failure taxonomy rather than a
  bare headline number — deliberately replacing an earlier 60% measured
  on five hand-picked easy instances.
- Turned that taxonomy into a root cause: 51% of the agent's patch
  applications failed, and isolating them by patch shape (97% success on
  single-hunk vs 2.5% on multi-hunk) pinned the loss on the patch
  parser's contiguous-block matching, not on model reasoning.
- Designed and ran a controlled experiment isolating context-construction
  strategy as a single independent variable (full-file dump vs.
  grep-targeted snippets vs. iterative tool-based exploration, same model
  and tasks), finding that a naive full-file approach outperformed a
  "targeted" snippet strategy on both solve rate and cost-per-success —
  a counterintuitive result surfaced by testing the idea rather than
  assuming it.
- Found, root-caused, and fixed multiple reliability bugs surfaced only
  by live runs — a patch-format mismatch between the model's trained
  output convention and the tool's expected input, and unbounded
  context/tool-output growth that triggered live API rate-limit failures
  — each caught, fixed with an offline regression test, and re-verified
  before re-running, rather than papered over in the results.
- Built a fully offline-testable agent harness (35 tests, a mocked LLM
  client driving real tool execution against local git fixtures) enabling
  zero-cost iteration ahead of any live API spend, with real per-run cost
  tracked directly from API usage fields throughout, not estimated.

## Citation

SWE-bench: Jimenez, C.E., et al. "SWE-bench: Can Language Models Resolve
Real-World GitHub Issues?" https://www.swebench.com/
