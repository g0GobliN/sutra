# Output optimization: before and after generation

Two different levers are easy to conflate: reducing what a model *reads*
(pre-generation) and reducing what a model *writes* (post-generation). SUTRA
optimizes the pre-generation input — tool results and, in active modes where
the host exposes the request, the whole outbound request. It does not shrink an
answer after generation.

## What SUTRA controls

**Pre-generation input shaping** has two layers:

- **Tool results** — oversized results are compressed by `engine.compress()` and
  replaced with a preview plus a recovery marker; `SUTRA_MAX_TOKENS` caps the
  preview where configured; a concise preview header states what was removed
  and how to restore it.
- **Request-wide hybrid optimizer** (`hybrid.py`) — on seams that expose the
  full outbound request (Hermes `llm_request`, the HTTP proxy,
  `sutra optimize-request`, and OpenCode's opt-in spoken-text extension),
  active modes compare the complete request with one immutable baseline. Older
  recoverable tool results are trimmed first; then preserve-gated prose
  compaction compacts instructions and memory entries, caps/compacts tool
  descriptions and strips `$schema` annotations without changing schema
  structure, older assistant history and extra tool results may become
  recoverable previews with retained markers, and optional policy guidance is
  added only when explicit output benefit pays for its added input/cache cost.

The savings here are *input* tokens: the model reads less on its next request.
They are measured in bytes and, when a tokenizer is named, in tokens
(`bench/maximum.py`, `bench/hybrid_stack.py`, `sutra optimize-request`).

**Post-generation output** — text a model already produced. SUTRA can store a
smaller copy for later reading (as it does for tool results), but it cannot
refund output tokens that were already billed. An output-side saving is only
real when the provider's own usage metadata shows fewer output tokens, which
means changing what the model was asked to produce, not post-processing its
answer.

## Optional, cost-gated behavioral guidance

Active modes include bounded terse-output and minimal-code guidance in the
agent policy (`policy.py`, Hermes frozen session section; measured 406 tokens
balanced / 498 aggressive per turn). Setting `SUTRA_POLICY_UNIFORM=1` selects
the experimental uniform carrier so every supported host delivers the same
bounded section through its own mechanism; it is off by default. The
request-wide hybrid controller can also insert that policy at a request seam
only when the caller supplies an expected-output benefit; `--inject-policy`
allows evaluation, but without the expected benefit the added input cost makes
the layer net-negative and it is rejected. The benefit is charged against the
added input/cache cost. `off` never injects it, and a host without a frozen
section or selected carrier is not charged by default.

## What this project does not do

- It does not post-process a model's final answer to claim a token saving.
  Already-billed output tokens are not refundable.
- It does not force behavioral policy into every request by default or claim an
  unmeasured output saving; the uniform carrier is opt-in and approval and
  measurement gates apply.
- It does not arrange or shape a provider's prompt prefix to exploit
  provider-side caching. The hybrid controller can charge a caller-supplied
  cache-invalidation penalty when a rewrite moves a cached prefix, but it does
  not reorder prompts or claim an unobserved cache saving.
- It does not report an output-token reduction unless a caller supplies output
  usage before and after a real change.

## How to measure the two separately

| Question | Metric | Where |
|---|---|---|
| Did the model read less? | input bytes and tokens per result, or whole-request bytes/tokens | `bench/maximum.py`, `bench/hybrid_stack.py`, [benchmark.md](benchmark.md) |
| Did the answer cost less? | provider-reported output tokens | `sutra cost --output N --output-price P` |
| What did SUTRA cost? | processing and validation time, `extra_cost` | [accounting.md](accounting.md) |
| Did quality hold? | task success, re-asks, restore rate | [ab-benchmark.md](ab-benchmark.md) (protocol; not yet run) |

A savings claim in this repository always names which of those rows it comes
from. Recovery markers keep elided tool results and history previews one
`sutra restore` away ([recovery.md](recovery.md) states the bounds); request
prose compaction is preserve-gated wording reduction rather than elision and
carries a marker only when a retained history preview is used (see
[contract.md](contract.md#10-request-wide-hybrid-optimizer)).
