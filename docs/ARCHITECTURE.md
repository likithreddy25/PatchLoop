# Architecture

How PatchLoop is put together, and why. For what's actually been run and
verified (vs. just built), see the top-level [README.md](../README.md)
build status and the phase `RESULTS.md` files it links to — this document
is about design, not results.

## The core idea: one Executor interface, two backends

Every tool the agent uses (`read_file`, `search_codebase`, `run_tests`,
`apply_patch` — [`agent/tools.py`](../agent/tools.py)) is written against
a small `Executor` protocol ([`agent/executor.py`](../agent/executor.py)):

```python
class Executor(Protocol):
    def run(self, cmd: list[str], cwd: str | None = None, input_text: str | None = None) -> ExecResult: ...
```

Two implementations:

- **`LocalExecutor`** — runs commands via `subprocess` against a plain
  host directory. Used exclusively in `tests/` — no Docker, no network,
  $0 cost. This is what makes the whole tool layer and the agent loop
  offline-testable (Phase 2's non-negotiable).
- **`DockerExecutor`** ([`sandbox/docker_executor.py`](../sandbox/docker_executor.py))
  — runs the same commands via `docker exec` against a live SWE-bench
  instance container. Handles three things a naive wrapper wouldn't:
  activating the instance's conda `testbed` environment on every exec
  (container state doesn't persist between separate `docker exec` calls),
  demuxing Docker's multiplexed stdout/stderr stream format for the
  stdin-piped path (`apply_patch`'s `git apply -`), and a client-level
  timeout so a hung test command can't block a batch run forever.

Tool code never knows which backend it's talking to. This is why the same
`apply_patch` implementation that's unit-tested against a tiny local git
fixture in `tests/test_tools.py` is the literal code that ran against
Django, sympy, and pylint's real containers in Phase 3/4.

## The agent loop

`PatchLoopAgent` ([`agent/loop.py`](../agent/loop.py)) is a manual
multi-turn loop over an OpenAI-compatible `chat.completions` tool-calling
API — not a framework, not the SDK's beta tool-runner, just the loop
itself: call the model, dispatch any tool calls it asks for, thread the
results back as `role: "tool"` messages, repeat until the model responds
with plain text or `max_turns` is hit. Deliberately manual, matching the
`test_agent.py` pattern from my FinSight project this mirrors: a thin,
inspectable loop is easier to unit-test with a mocked client and easier
to reason about when something goes wrong live (see Phase 3/4/5's
`RESULTS.md` files — every one of them traces a real failure back to a
specific tool call in a specific turn, which a black-box agent framework
would have made much harder to diagnose).

The loop is parameterized, not forked, for the three context strategies
in Phase 5:

- `enabled_tools: set[str] | None` — `None` gives the full four-tool set
  (the "iterative" strategy: explore via `search_codebase`/`read_file`
  before deciding what to read in full). A narrower set (just
  `apply_patch` + `run_tests`) is how the naive/targeted strategies force
  the agent to work from pre-seeded context instead of exploring.
- `extra_context: str` (a `run()` argument, not constructor state) —
  prepended to the first user message. Empty for iterative; a full-file
  or snippet dump (from `agent/context_builder.py`) for naive/targeted.
- `system_prompt` — swapped to `SYSTEM_PROMPT_NO_EXPLORATION` alongside
  the narrower tool set, so the model isn't told to explore with tools it
  doesn't have.

This is one implementation with three configurations, not three
implementations — which is also why Phase 5 could reuse Phase 4's
iterative results verbatim instead of re-running (and re-paying for) the
identical agent against the identical instances.

### Reliability details that came from real failures, not speculation

Every one of these exists because a real live run hit the failure it
guards against — see the phase `RESULTS.md` for the specific trace:

- **`apply_patch` accepts two diff formats.** The model reliably emits
  OpenAI's own `apply_patch` pseudo-format (`*** Begin Patch` / `*** Update
  File`) regardless of what the tool schema asks for (Phase 3, round 1).
  Rather than fight the model's trained convention, `agent/tools.py`
  parses it directly — matching each hunk's context as a contiguous text
  block, since the format carries no line numbers — alongside `git apply`
  for real unified diffs.
- **Retry-with-backoff on transient API errors** (`RateLimitError`,
  `APIConnectionError`, `InternalServerError`) — a batch run hit a live
  429 mid-batch (Phase 4).
- **Malformed tool-call JSON is fed back as a tool error, not raised.**
  A large pre-seeded context led to the model emitting invalid JSON
  arguments once (Phase 5); the loop now tells it to retry instead of
  crashing the whole run.
- **`run_tests` output is capped, tail-biased.** Without file-discovery
  tools, an agent can run an unscoped test command against a whole test
  suite; the resulting output, left uncapped, stays in the conversation
  on every later turn and can blow a rate limit on its own (Phase 5).
  Capped to the last N characters — not the first — because
  pytest/unittest print the pass/fail summary and tracebacks at the end.
- **`agent/context_builder.py`'s naive and targeted context are both
  size-capped per file.** The first version of `build_targeted_context`
  had no cap at all and produced a context larger than the "full file"
  strategy it was supposed to be a leaner alternative to (Phase 5).

None of these were designed in up front — they're what running the thing
for real, repeatedly, actually surfaced. That's the honest story, not a
retrofit.

## Eval harness

[`eval/`](../eval/) holds the harness work: `sanity_check/` verifies the
official `swebench` package's evaluation harness itself is trustworthy
(FAIL_TO_PASS tests genuinely fail on the base commit; the gold patch
genuinely resolves them) before any agent code runs against it —
everything downstream depends on this being true. `phase3/` and
`phase4/` are the single-instance and small-batch runners; both score
patches with the same official `swebench.harness.run_evaluation`
verified in the sanity check, never a self-rolled pass/fail check.

Failure categorization (Phase 4) is heuristic-first (empty diff → tool
error; diff touches none of the gold patch's files → wrong location; hit
`max_turns` → ran out of turns; otherwise → incomplete/incorrect fix),
then manually verified against each unresolved instance's actual trace
before being reported — the heuristic alone mislabeled one instance in
practice (flagged "ran out of turns" for an agent that had actually
finished within budget), which is exactly why the manual check exists
and why the README says this is semi-manual, not fully automated.

## Experiments

[`experiments/`](../experiments/) holds the Phase 5 context-strategy
comparison: `agent/context_builder.py` (naive/targeted context
construction, both via the same keyword-grep file-finding so the
comparison isolates content shape rather than conflating it with how
relevance was decided) and `run_context_experiment.py` (the runner,
which is resumable — it skips instances that already have a successful,
non-error result from a prior run, which is how the two mid-experiment
bug fixes only cost a re-run of the specific instances that had actually
failed, not the whole batch).

## What's not built

- **No shared cost-tracking module.** Every phase computes cost the same
  way (tokens from the API's own `usage` field × confirmed live pricing)
  but each script does it inline. Consolidating this was Phase 6, skipped
  for now — see the README.
- **No retry/repair loop beyond what's in the agent already.** If
  `apply_patch` fails, the agent can try again within its own turn
  budget (and sometimes does), but there's no separate orchestration
  layer that, say, re-prompts with a diff of what went wrong.
- **Instance/model selection is manual**, not a search or sweep — Phases
  3-5 use a fixed, deliberately small, deliberately diverse instance set
  chosen for small gold patches (fast/cheap runs), not a representative
  sample of SWE-bench Lite as a whole. See the README's non-negotiables.
